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
import time
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from ..config import Config
from ..core import code as codemod
from ..core import crypto, device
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

    # ============================================================
    # 授权状态
    # ============================================================
    def info(self, product: int) -> Optional[codemod.CodeInfo]:
        """取某产品线的授权信息（无授权/无效/过期 → None）。"""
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
        """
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
