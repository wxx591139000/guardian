"""guardian.client.guard —— 客户端门禁（使用方只需用这个类）。

设计目标：使用方接入只需 3 行

    from guardian.client import Guard
    g = Guard(CFG)
    if not g.check_download()[0]: return

内置了 sphdl 六次迭代验证过的所有坑：
  · 配置损坏 → 自动从 .bak 恢复 + 弹窗告知（不静默降级）
  · 设备指纹 → 后台预热，界面不卡
  · 台数校验 → 服务器不可达按 offline_grace_days 策略
  · 未授权 → 可试用不可导出（商业模式可配）
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from ..config import Config
from ..core import code as codemod
from ..core import crypto, device
from . import revocation as revmod
from .store import Store


class Guard:
    """授权门禁。

    log_fn: 可选日志回调 (level, text)，如 GUI 的 push_log。
            不传则静默（CLI 场景）。
    """

    def __init__(self, cfg: Config, log_fn: Optional[Callable] = None):
        self.cfg = cfg
        self._log = log_fn or (lambda level, text: None)

        # 初始化档位编码表（★ 必须在任何码操作之前）
        vals = []
        for p in cfg.products:
            for t in p.tiers:
                vals.append(t.value)
        vals.append(0)                      # 不分档产品用 0
        codemod.init_tier_table(vals)

        # 设备缓存文件跟程序放一起
        device.set_cache_file(cfg.home() / ".devcache.json")

        self.store = Store(cfg.home())
        self.store.load()

        # ★ 启动即后台预热指纹（不阻塞界面）
        device.warm_up_async()

        # 供 GUI 读取的启动提示（非空 → 必须弹窗）
        self.startup_warning = self.store.load_error

        # ★ 联网作废（吊销）状态（v1.1.0）：按产品线记录 {product_id: reason}
        self._rev = revmod.RevocationChecker(cfg, self._log)
        self._rev_lock = threading.RLock()
        self._revoked_products: dict[int, str] = {}
        self._block_acked: set[tuple[str, str]] = set()
        if self._rev.enabled and cfg.revocation.auto_start:
            self._rev.start(self.check_revocations)

    # ============================================================
    # 联网作废（吊销）
    # ============================================================
    def revoked_reason(self, product: int) -> str:
        """某产品线当前是否因作废被禁用；返回原因（空串 = 未作废）。"""
        with self._rev_lock:
            return self._revoked_products.get(int(product), "")

    def is_revoked(self, product: int) -> bool:
        return bool(self.revoked_reason(product))

    def check_revocations(self) -> dict:
        """立即拉取一次作废名单并更新状态。返回 {product_id: reason}。

        只在配置了服务端（report_endpoint 或 revocation.endpoint）时有效；
        没有服务端时直接返回 {}，行为与离线版完全一致。
        """
        if not self._rev.enabled:
            return {}
        codes = [c for c in self.store.all_codes().values() if c]
        hit, src, _ts = self._rev.refresh(codes)
        self._apply_hits(hit)
        return dict(self._revoked_products)

    def _apply_hits(self, hit: dict):
        stored = {c: int(p) for p, c in self.store.all_codes().items() if c}
        new_map: dict[int, str] = {}
        unknown = False
        for code, reason in hit.items():
            pid = stored.get(code)
            if pid is None:
                # 可能是另一个产品线的码：尝试本地解析出产品号
                info = codemod.verify_code(self.cfg.code_prefix, code)
                if info:
                    pid = int(info.product or 0)
                    if not pid and self.cfg.products:
                        pid = int(self.cfg.products[0].id)
            if pid:
                new_map.setdefault(int(pid), reason)
            else:
                unknown = True
        if unknown:
            # ★ fail-safe：证明作废但解析不出产品 → 全封（宁可多封也不错放）
            for p in self.cfg.products:
                new_map.setdefault(int(p.id), revmod._REASON_VOIDED)

        with self._rev_lock:
            old = self._revoked_products
            self._revoked_products = new_map

        for pid, reason in new_map.items():
            if pid not in old:
                p = self.cfg.product_of(pid)
                self._log("error",
                          f"🚫 授权码已作废：{p.name if p else pid}（{reason}）")
        for pid in old:
            if pid not in new_map:
                p = self.cfg.product_of(pid)
                self._log("ok", f"✅ 授权已恢复正常：{p.name if p else pid}")

    def _check_code_not_revoked(self, code: str) -> tuple[bool, str]:
        """激活时校验单个码是否作废。返回 (通过?, 作废原因)。"""
        if not self._rev.enabled:
            return True, ""
        stored = set(self.store.all_codes().values())
        codes = list(stored)
        if code and code not in codes:
            codes.append(code)
        hit, _src, _ts = self._rev.refresh(codes)
        # 只把「本机已有的码」的命中写进产品线状态；候选码单独判断，
        # 避免"拿一张作废码去激活"时把本机已授权的同产品线也连坐封掉。
        self._apply_hits({c: r for c, r in hit.items() if c in stored})
        if code in hit:
            return False, hit[code]
        return True, ""

    def _report_block_once(self, code: str, reason: str):
        """命中作废并拦下时，异步上报回执（每码每原因只报一次，失败静默）。"""
        if not code or not self._rev.enabled:
            return
        key = (code, reason)
        with self._rev_lock:
            if key in self._block_acked:
                return
            self._block_acked.add(key)

        def _job():
            dev = ""
            try:
                di = self.device_info(wait=0)
                dev = di.get("display", "") if isinstance(di, dict) else ""
            except Exception:
                pass
            self._rev.report_block(code, reason, dev, self._app_version())

        try:
            threading.Thread(target=_job, daemon=True).start()
        except Exception:
            pass

    def start_revoke_watch(self):
        """启动后台周期作废校验（构造时若 auto_start 已自动启动）。"""
        if self._rev.enabled:
            self._rev.start(self.check_revocations)

    def stop_revoke_watch(self):
        self._rev.stop()

    # ============================================================
    # 授权状态
    # ============================================================
    def info(self, product: int) -> Optional[codemod.CodeInfo]:
        """取某产品线的授权信息（无授权/无效/过期/已作废 → None）。

        ★ v1.1.0：产品线被作废 → 返回 None（"档位真降"）。
          未授权策略随之生效，不会出现"已作废但还显示 2000 条"的矛盾状态。
        """
        if self.revoked_reason(product):
            return None
        code = self.store.code_of(product)
        if not code:
            return None
        info = codemod.verify_code(self.cfg.code_prefix, code)
        if not info:
            return None
        # ★ v1 老码没有产品线（product=0）→ 视为第一个产品
        if not info.product and self.cfg.products:
            info.product = self.cfg.products[0].id
        if info.product != int(product):
            # 码的产品线与请求的不符（防：把 A 产品码当 B 产品码用）
            return None
        if self._expired(product, info):
            return None
        # 设备绑定校验
        if info.device_bound:
            tok = info.bind4.hex()
            ok, msg = device.check_device(tok, self.cfg.device_policy.components,
                                          self.cfg.device_policy.match_threshold)
            if not ok:
                return None
        return info

    def _expired(self, product: int, info: codemod.CodeInfo) -> bool:
        if info.is_permanent:
            return False
        started = self.store.activated_at.get(int(product))
        if not started:
            return False
        try:
            t0 = time.mktime(time.strptime(started[:19], "%Y-%m-%dT%H:%M:%S"))
        except Exception:
            return False
        return (time.time() - t0) > info.days * 86400

    def is_licensed(self, product: int) -> bool:
        return self.info(product) is not None

    def any_licensed(self) -> bool:
        return any(self.is_licensed(p.id) for p in self.cfg.products)

    def label(self, product: int) -> str:
        if self.revoked_reason(product):
            return "未授权（已作废）"
        i = self.info(product)
        if not i:
            return "未授权"
        return self.cfg.label_of(i.product, i.tier)

    # ============================================================
    # 激活
    # ============================================================
    def activate(self, code: str) -> tuple[bool, str]:
        """激活授权码。返回 (成功, 提示文字)。

        校验顺序（顺序很重要，错一步就白折腾）：
          ① 格式/签名/档位合法
          ② 产品线已知
          ③ 设备绑定（若码是绑机码）
          ④ ★ 台数上限（联网问服务器）
          ⑤ 写入并保存
        """
        code = (code or "").strip()
        if not code:
            return False, "请输入授权码"

        info = codemod.verify_code(self.cfg.code_prefix, code)
        if not info:
            return False, "授权码无效（格式或签名不符）"

        # ★ v1 码（最老码型）没有产品线字段 → product=0
        #   这种码必须自动归属「第一个产品」，否则老客户升级后无法激活。
        #   （sphdl 里 ver=1 的 4 个老码就是这么处理的，已售码永远有效）
        effective_product = info.product
        if not effective_product and self.cfg.products:
            effective_product = self.cfg.products[0].id
            info.product = effective_product
            self._log("info",
                      f"ℹ 这是最早期的码型（无产品线），"
                      f"已按第一个产品「{self.cfg.products[0].name}」处理")

        prod = self.cfg.product_of(effective_product)
        if not prod:
            return False, f"这个码属于未知产品线（{effective_product}），请确认版本"

        if prod.is_tiered and not prod.tier_of(info.tier):
            return False, (f"档位 {info.tier} 不在 {prod.name} 的档位列表里，"
                           "可能是旧版码或伪造")

        # ---- 作废校验（联网；只在能证明作废时拒绝）----
        if self._rev.enabled:
            ok_rev, why = self._check_code_not_revoked(info.code)
            if not ok_rev:
                self._log("error",
                          f"🚫 授权码已作废，拒绝激活：{info.code[:18]}…（{why}）")
                self._report_block_once(info.code, why)
                return False, f"这个授权码已被作废（{why}），无法激活。\n如有疑问请联系发布方。"

        # ---- 设备绑定 ----
        if info.device_bound:
            ok, msg = device.check_device(
                info.bind4.hex(), self.cfg.device_policy.components,
                self.cfg.device_policy.match_threshold)
            if not ok:
                return False, (f"{msg}。\n"
                               "如需在新电脑使用，请联系发布方换绑。")

        # ---- 台数上限 ----
        if info.max_devices:
            allowed, msg = self.check_device_limit(code, info.max_devices)
            if not allowed:
                return False, msg

        # ---- 写入 ----
        old = self.store.code_of(info.product)
        self.store.set_code(info.product, info.code)
        if not self.store.save():
            # 写失败要回滚，不能让界面显示成功但重启就没了
            if old:
                self.store.set_code(info.product, old)
            else:
                self.store.clear(info.product)
            return False, ("授权已读取，但保存失败（目录可能只读或被安全软件拦截）。\n"
                           f"请检查：{self.cfg.home()}")

        self._log("ok", f"✅ 授权已激活：{codemod.describe(info, self.cfg.label_of)}")
        self._report_activation(info.code)
        return True, f"激活成功：{self.cfg.label_of(info.product, info.tier)}"

    def deactivate(self, product: Optional[int] = None) -> bool:
        """清除授权（售后用）。product=None → 清全部。"""
        self.store.clear(product)
        return self.store.save()

    # ============================================================
    # 台数上限
    # ============================================================
    def check_device_limit(self, code: str, max_devices: int) -> tuple[bool, str]:
        """向服务端确认「本码已用台数」是否超限。

        ★ 断网处理由 `cfg.device_policy.offline_grace_days` 决定：
            None → 一律放行（最宽松）
            0    → 拒绝
            N>0  → 放行但记录联网截止时间（由使用方自行实现定期校验）
        """
        if not self.cfg.report_endpoint or not self.cfg.report_enabled:
            return True, ""

        grace = self.cfg.device_policy.offline_grace_days
        try:
            dev_code = device.display_code(self.cfg.device_policy.components)
            payload = {
                "code": code,
                "device": dev_code,
                "version": self._app_version(),
                "max_devices": int(max_devices),
            }
            req = urllib.request.Request(
                self.cfg.report_endpoint,
                data=json.dumps(payload).encode("utf-8"),
                method="POST")
            req.add_header("Content-Type", "application/json")
            req.add_header("User-Agent", f"{self.cfg.app_name}/1.0")
            with urllib.request.urlopen(req, timeout=8) as r:
                resp = json.loads(r.read().decode("utf-8"))
        except Exception:
            # 网络问题 —— 按策略处理
            if grace == 0:
                return False, ("无法连接授权服务器，无法校验设备数量。\n"
                               "请检查网络后重试。")
            return True, ""

        if isinstance(resp, dict) and resp.get("allowed") is False:
            used = resp.get("devices")
            return False, (
                f"此授权码只允许在 {max_devices} 台设备上使用，"
                f"目前已有 {used} 台激活。\n"
                "如需在新设备使用，请联系发布方"
                "（可为您增加设备数或解绑旧设备）。")
        return True, ""

    # ============================================================
    # 功能门禁
    # ============================================================
    def check_action(self, product: int, action: str = "download") -> tuple[bool, str]:
        """检查某个受保护动作是否被允许。

        action: "download" / "export" / "use"

        ★ v1.1.0：启用服务端时，导出/下载前会校验作废名单：
          ① 已知作废 → 直接拒绝
          ② 校验结果太旧 → 当场同步拉一次（短超时）
          ③ 超过 offline_grace_hours 未成功校验 → 拒绝导出（允许试用）
          注意：只有 "download"/"export" 受离线宽限约束；"use"（试用）不受影响。
        """
        pid = int(product)
        if self._rev.enabled and action in ("download", "export"):
            verb = "下载" if action == "download" else "导出"
            reason = self.revoked_reason(pid)
            if reason:
                self._report_block_once(self.store.code_of(pid), reason)
                return False, (f"授权码已被作废（{reason}），无法继续{verb}。\n"
                               "如有疑问请联系发布方。")
            if self._rev.needs_action_check():
                try:
                    self.check_revocations()
                except Exception:
                    pass
                reason = self.revoked_reason(pid)
                if reason:
                    self._report_block_once(self.store.code_of(pid), reason)
                    return False, (f"授权码已被作废（{reason}），无法继续{verb}。\n"
                                   "如有疑问请联系发布方。")
            if self._rev.offline_expired():
                grace = self.cfg.revocation.offline_grace_hours
                return False, ("需要联网验证授权后才能"
                               f"{verb}：已超过 {grace} 小时未成功连接授权服务器。\n"
                               "请检查网络后重试（试用/预览不受影响）。")
        info = self.info(product)
        if info:
            return True, ""

        pol = self.cfg.unlicensed
        if action == "download" and not pol.allow_download:
            return False, pol.message
        if action == "export" and not pol.allow_export:
            return False, pol.message
        if action == "use" and pol.capture_limit > 0:
            # 有试用额度 → 由调用方自己按数量判断
            return True, ""
        return True, ""

    def unlicensed_capture_limit(self, product: int) -> int:
        """未授权时允许处理的条数上限（0=不限）。已授权 → 返回 0（不限）。"""
        if self.is_licensed(product):
            return 0
        return int(self.cfg.unlicensed.capture_limit or 0)

    # ============================================================
    # 上报
    # ============================================================
    def _report_activation(self, code: str):
        if not self.cfg.report_endpoint or not self.cfg.report_enabled:
            return
        def _job():
            try:
                dev_code = device.display_code(self.cfg.device_policy.components)
                payload = {
                    "code": code,
                    "device": dev_code,
                    "version": self._app_version(),
                }
                req = urllib.request.Request(
                    self.cfg.report_endpoint,
                    data=json.dumps(payload).encode("utf-8"),
                    method="POST")
                req.add_header("Content-Type", "application/json")
                req.add_header("User-Agent", f"{self.cfg.app_name}/1.0")
                urllib.request.urlopen(req, timeout=6).read()
            except Exception:
                pass                     # ★ 上报失败必须静默，绝不阻断客户使用
        import threading
        threading.Thread(target=_job, daemon=True).start()

    def _app_version(self) -> str:
        try:
            import sys as _s
            mod = _s.modules.get(self.cfg.app_name.lower())
            return getattr(mod, "__version__", "0.0.0")
        except Exception:
            return "0.0.0"

    # ============================================================
    # 设备信息展示（授权弹窗用）
    # ============================================================
    def device_info(self, wait: float = 0.0) -> dict:
        """返回本机设备码 / 绑定串。

        ★ 默认非阻塞（`wait=0`）：只读缓存，未预热完成时返回 ready=False。
          适用于"后台刷新界面"场景 —— 绝不能阻塞 GUI 线程。

        ★ 但**授权弹窗必须传 wait**：客户点开"显示设备码"时，
          如果指纹还没预热完，返回空会让客户以为功能坏了。
          （实测：构造 Guard 后立刻取是空的，约需 1.8 秒才就绪）

        参数：
            wait: 最多等待几秒。推荐授权弹窗用 `wait=5`。
                  0 = 不等待（默认，纯读缓存）

        返回：
            {"ready": bool, "display": "XXXX-XXXX-XXXX-XXXX",
             "token": "8位hex"}
            ready=False 时 display/token 为空字符串。

        用法：
            # GUI 状态栏（非阻塞）
            di = guard.device_info()
            # 授权弹窗（允许等）
            di = guard.device_info(wait=5)
        """
        names = self.cfg.device_policy.components
        comps = device.cached_components(names)

        if not comps and wait > 0:
            # 现场等待预热完成（最多 wait 秒，每 100ms 查一次）
            deadline = time.time() + float(wait)
            while time.time() < deadline:
                comps = device.cached_components(names)
                if comps:
                    break
                device.warm_up_async()      # 确保有线程在跑
                time.sleep(0.1)

        if not comps:
            return {"ready": False, "display": "", "token": ""}

        import hashlib
        h = hashlib.sha256("|".join(comps).encode()).hexdigest()[:16].upper()
        disp = "-".join(h[i:i + 4] for i in range(0, 16, 4))
        bs = bytearray()
        for c in comps:
            bs.append(int(c[:2], 16) if c else 0)
        return {"ready": True, "display": disp, "token": bs.hex()}
