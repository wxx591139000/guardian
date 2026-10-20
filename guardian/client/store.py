"""guardian.client.store —— 配置持久化（含自动备份与损坏恢复）。

★★ v2.1.8 血泪教训：客户报「重启软件后授权丢失了」

  真实原因**不是授权失效**，而是：
    · config.json 损坏（写入时断电 / 磁盘满 → JSON 截断）
    · config.json 被杀软/清理工具删除
  而旧实现把整个 json.loads 包在一个 try 里 → 异常就回默认档（=未授权），
  **并且一个字都不提示** → 客户只能得出"我的码废了"的错误结论。

  三条铁律：
  ① save() 成功后同步 .bak（用 copy2 保证字节一致，不要重新序列化）
  ② load() 失败时按三条路径分别处理，每条都记录原因
  ③ 启动时若有加载异常 → 日志 + 弹窗，弹窗必写
     「同一个授权码可以重复激活，不会失效」
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Optional


class Store:
    """授权与设置持久化。

    文件布局（便携式，跟程序放一起）：
        <home>/config.json       设置 + 授权码（按产品线分槽）
        <home>/config.json.bak   自动备份
    """

    def __init__(self, home: str | Path, filename: str = "config.json"):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.path = self.home / filename
        self.bak = self.path.with_suffix(self.path.suffix + ".bak")

        # ---- 运行时数据 ----
        self.codes: dict[int, str] = {}          # 产品号 → 授权码
        self.activated_at: dict[int, str] = {}   # 产品号 → 首次激活时间
        self.settings: dict = {}

        # ★ 加载异常原因（非空 → 界面必须提示）
        self.load_error: str = ""
        self.recovered_from_backup: bool = False

    # ------------------------------------------------------------
    # 读
    # ------------------------------------------------------------
    def load(self) -> "Store":
        self.load_error = ""
        self.recovered_from_backup = False
        data = None

        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            # ① 文件不存在：可能是首次运行，也可能是被杀软删了
            if self.bak.exists():
                data = self._read_bak(reason="配置文件丢失")
            # 没有备份 → 首次运行，不报错
        except Exception as e:
            # ② 文件损坏（断电/磁盘满/写入中断）
            if self.bak.exists():
                data = self._read_bak(reason=f"配置文件损坏（{type(e).__name__}）")
            else:
                self.load_error = (
                    f"配置文件损坏（{type(e).__name__}），且没有备份，"
                    "授权需要重新激活。\n"
                    "同一个授权码可以重复激活，不会失效。")

        if isinstance(data, dict):
            self._apply(data)
        return self

    def _read_bak(self, reason: str) -> Optional[dict]:
        try:
            d = json.loads(self.bak.read_text(encoding="utf-8"))
            self.recovered_from_backup = True
            self.load_error = (
                f"{reason}，已从备份 config.json.bak 恢复（含授权码）。\n"
                "原文件可能被杀毒软件或清理工具删除，"
                "建议把本程序所在目录加入杀软白名单。")
            return d
        except Exception:
            self.load_error = (
                f"{reason}，备份也无法读取，授权需要重新激活。\n"
                "同一个授权码可以重复激活，不会失效。")
            return None

    def _apply(self, d: dict):
        raw = d.get("codes") or {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                try:
                    if v:
                        self.codes[int(k)] = str(v)
                except Exception:
                    continue
        raw_at = d.get("activated_at") or {}
        if isinstance(raw_at, dict):
            for k, v in raw_at.items():
                try:
                    self.activated_at[int(k)] = str(v)
                except Exception:
                    continue
        st = d.get("settings")
        if isinstance(st, dict):
            self.settings = dict(st)

    # ------------------------------------------------------------
    # 写
    # ------------------------------------------------------------
    def save(self) -> bool:
        payload = {
            "codes": {str(k): v for k, v in self.codes.items() if v},
            "activated_at": {str(k): v for k, v in self.activated_at.items()},
            "settings": self.settings,
            "_saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        try:
            self.path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8")
            # ★ 写成功后同步备份（copy2 保证字节一致）
            try:
                shutil.copy2(self.path, self.bak)
            except Exception:
                pass
            return True
        except Exception:
            return False

    # ------------------------------------------------------------
    # 授权码操作
    # ------------------------------------------------------------
    def code_of(self, product: int) -> str:
        return self.codes.get(int(product), "")

    def set_code(self, product: int, code: str):
        p = int(product)
        if code:
            self.codes[p] = code
            if p not in self.activated_at:
                self.activated_at[p] = time.strftime("%Y-%m-%dT%H:%M:%S")
        else:
            self.codes.pop(p, None)
            self.activated_at.pop(p, None)

    def all_codes(self) -> dict[int, str]:
        return dict(self.codes)

    def clear(self, product: Optional[int] = None):
        if product is None:
            self.codes.clear()
            self.activated_at.clear()
        else:
            self.codes.pop(int(product), None)
            self.activated_at.pop(int(product), None)
