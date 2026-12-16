"""guardian.client.revocation —— 联网作废（吊销）名单客户端。

★ 从 v1.1.0 起，「作废」不再只是台账标记：
  只要配置了服务端（`report_endpoint` 非空，或显式 `revocation.endpoint`），
  Guard 会按下面的时机向服务端拉取作废名单：

    ① 激活时   —— 作废码直接拒绝激活
    ② 导出/下载前 —— 距上次成功校验超过 `action_max_age_seconds` 就当场拉一次
    ③ 周期     —— 后台线程每 `interval_seconds` 拉一次（默认 5 分钟）

  命中后：该码对应的产品线立即失效（Guard.info() 返回 None，档位真降），
  其它产品线不受影响（按产品线隔离）。

设计规则（来自 sphdl 2026-12-13 审计的 D1–D5）：
  · 只有「可信的成功响应」才算数：HTTP 200 且 ok:true 且 revoked 是数组
  · 网络失败不凭空封号：用缓存（限 TTL）里**明确列出**的码；缓存没有 = 放行
  · 但也不给「永久离线」留门：超 `offline_grace_hours` 未成功校验 →
    禁止导出/下载（试用/捕获照常）
  · 接口地址只从 Config 来，**不读环境变量**（防被 SPHDL_REVOKE_URL 这类方式劫持）
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from ..config import Config

CACHE_NAME = ".revocation_cache.json"

_REASON_VOIDED = "授权码已作废"


def derive_endpoint(cfg: Config) -> str:
    """吊销接口地址：显式配置优先；否则由 report_endpoint 推导。"""
    rv = cfg.revocation
    if rv.endpoint:
        return rv.endpoint.strip()
    base = (cfg.report_endpoint or "").strip()
    if not base:
        return ""
    # .../api/report → .../api/revoked；其它形式兜底为 base + /api/revoked
    p = urllib.parse.urlsplit(base)
    path = p.path.rstrip("/")
    if path.endswith("/api/report"):
        path = path[: -len("/api/report")] + "/api/revoked"
    else:
        path = path + "/api/revoked"
    return urllib.parse.urlunsplit((p.scheme, p.netloc, path, "", ""))


def cache_path(cfg: Config) -> Path:
    return cfg.home() / CACHE_NAME


def _load_cache(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_cache(path: Path, codes: dict, verified: bool, ts: float):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps({
            "ts": int(ts),
            "verified": bool(verified),
            "codes": codes,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _get_json(url: str, timeout: float) -> Optional[dict]:
    try:
        req = urllib.request.Request(url, method="GET")
        req.add_header("User-Agent", "guardian-client/1.1")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
        d = json.loads(raw)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def fetch(codes: list[str], cfg: Config) -> tuple[dict, str, float]:
    """拉取吊销名单并筛出我们关心的码。

    返回 (命中字典 {code: reason}, 来源, 最近一次成功校验时间戳)：
      来源 = "net"   联网成功（已写缓存）
           = "cache" 网络失败，用未过期的缓存
           = "none"  网络失败且无可信缓存（调用方应放行；离线宽限另算）
    """
    endpoint = derive_endpoint(cfg)
    if not endpoint:
        return {}, "none", 0.0

    codes = [c for c in (codes or []) if c]
    q = ""
    if codes:
        q = "?codes=" + urllib.parse.quote(",".join(codes), safe=",")
    resp = _get_json(endpoint + q, float(cfg.revocation.timeout_seconds))

    path = cache_path(cfg)

    # 可信的成功响应：ok:true 且 revoked 是 list
    if isinstance(resp, dict) and resp.get("ok") is True \
            and isinstance(resp.get("revoked"), list):
        full: dict[str, str] = {}
        for it in resp.get("revoked") or []:
            try:
                if isinstance(it, dict) and it.get("code"):
                    full[str(it["code"])] = str(it.get("reason") or _REASON_VOIDED)
            except Exception:
                continue
        ts = time.time()
        _save_cache(path, full, verified=True, ts=ts)
        hit = {c: full[c] for c in codes if c in full}
        return hit, "net", ts

    # 网络失败 → 看缓存（限 TTL，且只认成功过的）
    cache = _load_cache(path)
    ts = float(cache.get("ts") or 0)
    cached = cache.get("codes")
    verified = bool(cache.get("verified"))
    age = (time.time() - ts) if ts else -1
    ttl = int(cfg.revocation.cache_ttl_seconds)

    if (not verified) or (not isinstance(cached, dict)) or age < 0 or age > ttl:
        return {}, "none", ts

    hit = {c: str(cached[c]) for c in codes if c in cached}
    return hit, "cache", ts


class RevocationChecker:
    """客户端侧的作废状态机（Guard 内部使用，也可单独用）。"""

    def __init__(self, cfg: Config, log_fn: Optional[Callable] = None):
        self.cfg = cfg
        self._log = log_fn or (lambda level, text: None)
        self.endpoint = derive_endpoint(cfg)
        self.enabled = cfg.revocation_enabled() and bool(self.endpoint)
        self._lock = threading.RLock()
        self.last_ok_ts: float = 0.0     # 最近一次成功校验时间（0=从未）
        self.src: str = "none"
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        # 读取上次缓存里的成功时间，让离线宽限在重启后仍然连续
        if self.enabled:
            c = _load_cache(cache_path(cfg))
            try:
                t = float(c.get("ts") or 0)
                if t and c.get("verified"):
                    self.last_ok_ts = t
            except Exception:
                pass

    # ------------------------------------------------------------
    # 刷新
    # ------------------------------------------------------------
    def refresh(self, codes: list[str]) -> tuple[dict, str, float]:
        hit, src, ts = fetch(codes, self.cfg)
        with self._lock:
            self.src = src
            if src == "net":
                self.last_ok_ts = ts
            elif src == "cache":
                self.last_ok_ts = ts
            elif ts > self.last_ok_ts:
                # 缓存过期了，但成功校验时间仍用于离线宽限计算
                self.last_ok_ts = ts
        return hit, src, ts

    def offline_expired(self) -> bool:
        grace = self.cfg.revocation.offline_grace_hours
        if grace is None or not self.enabled:
            return False
        if not self.last_ok_ts:
            return True
        return (time.time() - self.last_ok_ts) > float(grace) * 3600

    def needs_action_check(self) -> bool:
        """导出/下载前是否需要当场拉一次名单。"""
        max_age = self.cfg.revocation.action_max_age_seconds
        if max_age is None:
            return False
        if self.last_ok_ts <= 0:
            return True
        return (time.time() - self.last_ok_ts) > float(max_age)

    # ------------------------------------------------------------
    # 后台周期线程
    # ------------------------------------------------------------
    def start(self, check_fn: Callable[[], object], initial_delay: float = 2.0):
        """启动后台周期校验线程（只启动一次）。"""
        if not self.enabled:
            return
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()

            def _loop():
                if initial_delay > 0:
                    self._stop.wait(float(initial_delay))
                while not self._stop.is_set():
                    try:
                        check_fn()
                    except Exception:
                        pass
                    interval = max(5, int(self.cfg.revocation.interval_seconds or 300))
                    if self._stop.wait(float(interval)):
                        break

            t = threading.Thread(target=_loop, daemon=True,
                                 name="guardian-revoke-watch")
            self._thread = t
            t.start()

    def stop(self):
        self._stop.set()
        with self._lock:
            t = self._thread
        if t and t.is_alive():
            t.join(timeout=2.0)

    # ------------------------------------------------------------
    # 被拦截回执（P2：让后台知道"真的拦到了"）
    # ------------------------------------------------------------
    def report_block(self, code: str, reason: str, device: str = "",
                     version: str = "") -> bool:
        """命中作废并拦截时上报一条回执（失败静默，绝不阻断用户）。"""
        if not self.enabled or not code:
            return False
        endpoint = self.endpoint
        if endpoint.endswith("/api/revoked"):
            ack_url = endpoint[: -len("/api/revoked")] + "/api/revoked_ack"
        else:
            ack_url = endpoint.rstrip("/") + "/api/revoked_ack"
        try:
            payload = {"code": code, "device": device or "",
                       "version": version or "", "reason": reason or ""}
            req = urllib.request.Request(
                ack_url, data=json.dumps(payload).encode("utf-8"), method="POST")
            req.add_header("Content-Type", "application/json")
            req.add_header("User-Agent", "guardian-client/1.1")
            with urllib.request.urlopen(req, timeout=3) as _r:
                _r.read()
            return True
        except Exception:
            return False
