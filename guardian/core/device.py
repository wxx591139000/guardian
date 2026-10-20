"""guardian.core.device —— 设备指纹（多分量 + 容错匹配）。

★★ 核心设计：**4 项取 2，而不是整串哈希**

  为什么（sphdl 血泪）：早期用 SHA256(cpu|board|disk) 拼成一串，
  客户换一块硬盘、重装系统 → 整串全变 → 绑定码立刻失效 → 大量售后。

  行业通行做法（JetBrains / Cryptlex / Keygen / 万兴 / Foxit）：
  取 3~5 项独立分量，**允许 N 项不匹配**。

  本项目默认 4 项取 2：
    换硬盘   ✓ 通过（3 项仍匹配）
    换主板   ✓ 通过
    重装系统 ✓ 通过（只 MachineGuid 变）
    换整机   ✗ 拒绝（4 项全变）

★ 性能铁律（sphdl 实测：旧的逐项采集要 3682ms，启动卡 4 秒）
  ① 一条命令一次拿全所有分量（不要每项一个进程，每个都等超时）
  ② 内存缓存：进程内只采一次
  ③ 磁盘缓存：跨启动复用（默认 30 天）
  ④ ★ 后台线程预热：GUI 渲染路径只准读缓存，绝不准触发采集

跨平台：目前支持 Windows（PowerShell CIM）。Linux/macOS 走
`平台适配器` 接口，未实现时返回空分量（绑定功能自动降级为"不校验"，
绝不会因为取不到指纹而锁死用户）。
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

CACHE_TTL_DAYS = 30
_CACHE_FILE = ".devcache.json"

# 进程内缓存（单元素列表，避免模块级重绑定）
_MEM: list = [None]
_LOCK = threading.Lock()
_WARMING = [False]


# ============================================================
# 采集（Windows）
# ============================================================
def _run_ps(script: str, timeout: float = 8.0) -> str:
    """跑一条 PowerShell 命令，返回 stdout。失败返回空串。"""
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = subprocess.SW_HIDE
    except Exception:
        si = None
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, text=True, timeout=timeout,
            startupinfo=si,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return (p.stdout or "").strip()
    except Exception:
        return ""


# ★ 一条命令拿全 4 项 —— 这是启动从 3.7s 降到 1s 的关键
_PS_ALL = r"""
$ErrorActionPreference='SilentlyContinue'
$mg = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Cryptography' -Name MachineGuid).MachineGuid
$bb = (Get-CimInstance Win32_BaseBoard).SerialNumber
$cpu = (Get-CimInstance Win32_Processor).ProcessorId
$dk = (Get-CimInstance Win32_DiskDrive | Select-Object -First 1).SerialNumber
Write-Output "$mg|$bb|$cpu|$dk"
"""


def _collect_windows() -> dict:
    out = _run_ps(_PS_ALL)
    if not out or "|" not in out:
        return {}
    parts = out.split("|")
    while len(parts) < 4:
        parts.append("")
    names = ("machine_guid", "board_uuid", "cpu_id", "disk_serial")
    return {n: parts[i].strip() for i, n in enumerate(names)}


def _collect_linux() -> dict:
    """Linux：/etc/machine-id + DMI 文件（无 root 也能读大部分）。"""
    d = {}
    try:
        d["machine_guid"] = Path("/etc/machine-id").read_text().strip()
    except Exception:
        pass
    for key, path in (("board_uuid", "/sys/class/dmi/id/product_uuid"),
                      ("cpu_id", "/proc/cpuinfo"),
                      ("disk_serial", "/sys/block/sda/device/serial")):
        try:
            txt = Path(path).read_text(errors="ignore")
            if key == "cpu_id":
                # 从 cpuinfo 里取 model name 行
                for ln in txt.splitlines():
                    if ln.lower().startswith("model name"):
                        txt = ln.split(":", 1)[1].strip()
                        break
            d[key] = txt.strip()[:128]
        except Exception:
            pass
    return d


def _collect_darwin() -> dict:
    """macOS：用 ioreg 取硬件序列号。"""
    d = {}
    for key, cmd in (
        ("machine_guid", "ioreg -rd1 -c IOPlatformExpertDevice | "
                         "awk -F\\\" '/IOPlatformUUID/{print $4}'"),
        ("board_uuid", "ioreg -rd1 -c IOPlatformExpertDevice | "
                       "awk -F\\\" '/board-id/{print $4}'"),
        ("cpu_id", "sysctl -n machdep.cpu.brand_string"),
        ("disk_serial", "system_profiler SPStorageDataType 2>/dev/null | "
                        "awk '/Serial Number/{print $4; exit}'"),
    ):
        try:
            r = subprocess.run(cmd, shell=True, capture_output=True,
                               text=True, timeout=6)
            v = (r.stdout or "").strip()
            if v:
                d[key] = v[:128]
        except Exception:
            pass
    return d


def collect_raw() -> dict:
    """采集原始分量（未哈希）。带磁盘缓存。"""
    # ① 内存缓存
    if _MEM[0] is not None:
        return dict(_MEM[0])

    # ② 磁盘缓存
    cf = Path(_CACHE_FILE)
    try:
        if cf.exists():
            obj = json.loads(cf.read_text(encoding="utf-8"))
            ts = float(obj.get("_ts", 0))
            if time.time() - ts < CACHE_TTL_DAYS * 86400 and obj.get("raw"):
                _MEM[0] = dict(obj["raw"])
                return dict(_MEM[0])
    except Exception:
        pass

    # ③ 真采集
    sysname = platform.system()
    try:
        if sysname == "Windows":
            raw = _collect_windows()
        elif sysname == "Linux":
            raw = _collect_linux()
        elif sysname == "Darwin":
            raw = _collect_darwin()
        else:
            raw = {}
    except Exception:
        raw = {}

    if raw:
        _MEM[0] = dict(raw)
        try:
            cf.write_text(json.dumps({"_ts": time.time(), "raw": raw},
                                     ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    return dict(raw)


# ============================================================
# 分量与展示码
# ============================================================
def components(names: tuple[str, ...] = ("machine_guid", "board_uuid",
                                        "cpu_id", "disk_serial")) -> list[str]:
    """返回每个分量的哈希（顺序与 names 一致）。

    ★ 顺序会写进绑定串 —— 发出过绑定码后**不要改顺序**，
      否则所有已发绑定码失效。
    """
    raw = collect_raw()
    out = []
    for n in names:
        v = (raw.get(n) or "").strip()
        if not v or v in ("None", "0", "To be filled by O.E.M."):
            out.append("")               # 缺失分量留空，不参与匹配
            continue
        out.append(hashlib.sha256(v.encode("utf-8", "ignore"))
                   .hexdigest()[:16])
    return out


def display_code(names: tuple[str, ...] = ("machine_guid", "board_uuid",
                                          "cpu_id", "disk_serial")) -> str:
    """给人看的设备码：XXXX-XXXX-XXXX-XXXX。

    ★ 这是**拼接后再哈希**，只用于展示/水印/上报，
      **不能**用于绑定校验（无法反推分量 → 无法做容错匹配）。
    """
    comps = components(names)
    joined = "|".join(comps)
    h = hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16].upper()
    return "-".join(h[i:i + 4] for i in range(0, 16, 4))


def bind_token(names: tuple[str, ...] = ("machine_guid", "board_uuid",
                                        "cpu_id", "disk_serial")) -> str:
    """绑定串：各分量取首字节 → 8 位 hex（如 163145d5）。

    ★ 为什么需要这个（sphdl 实战）：
      发码在服务端进行，只能拿到客户发来的**短串**；而"4 项取 2"校验
      需要各分量。展示码是拼接后哈希，**反推不出来**。
      所以客户端要额外显示这个 8 位绑定串给客户，作者填它才能容错。
      填展示码则只能严格比对（退化为整串匹配）。
    """
    comps = components(names)
    bs = bytearray()
    for c in comps:
        if not c:
            bs.append(0)
        else:
            bs.append(int(c[:2], 16))
    return bytes(bs).hex()


def components_from_token(token: str, n: int = 4) -> list[str]:
    """把 8 位绑定串还原成"伪分量"（只保留首字节信息）。

    匹配时只需比较首字节，所以够用。
    """
    t = (token or "").strip().lower()
    if len(t) != n * 2:
        return []
    out = []
    for i in range(n):
        b = t[i * 2:i * 2 + 2]
        try:
            int(b, 16)
        except Exception:
            return []
        out.append(b)
    return out


def bind_matches(expected: list[str], actual: list[str],
                 threshold: int = 2) -> bool:
    """容错匹配：expected 与 actual 里至少 threshold 个分量相同即通过。

    expected: 发码时记录的绑定信息（可能是 8 位 token 拆出的首字节，
              也可能是完整分量）
    actual:   本机实时分量

    ★ 比较时只取**共同长度**的前缀（token 只有 2 字符，完整分量 16 字符），
      所以用 startswith 判断，不能直接 == 。
    """
    if not expected or not actual:
        return True                     # 取不到指纹 → 不阻止（宁可放过）
    hit = 0
    n = min(len(expected), len(actual))
    for i in range(n):
        e, a = expected[i], actual[i]
        if not e or not a:
            continue
        if a.startswith(e) or e.startswith(a):
            hit += 1
    return hit >= threshold


def check_device(bind_info: str, names: tuple[str, ...] = ("machine_guid",
                                                          "board_uuid",
                                                          "cpu_id",
                                                          "disk_serial"),
                 threshold: int = 2) -> tuple[bool, str]:
    """校验本机是否匹配绑定信息。

    bind_info 支持两种格式：
      · 8 位 hex 绑定串（推荐，容错生效）
      · XXXX-XXXX-XXXX-XXXX 展示码（退化为严格比对）

    返回 (ok, 原因)。取不到指纹时**放行**（不能因为采集失败锁死用户）。
    """
    actual = components(names)
    if not any(actual):
        return True, "无法读取本机硬件信息，已放行"

    b = (bind_info or "").strip()
    if not b:
        return True, "未绑定"

    # 绑定串格式
    if len(b.replace("-", "")) == len(names) * 2:
        exp = components_from_token(b.replace("-", ""), len(names))
        if exp and bind_matches(exp, actual, threshold):
            return True, "绑定串匹配"
        if exp:
            return False, "此授权码已绑定其他电脑"

    # 展示码格式（严格）
    if display_code(names).upper() == b.upper():
        return True, "设备码完全匹配"

    return False, "此授权码已绑定其他电脑"


# ============================================================
# 异步预热（GUI 启动不阻塞）
# ============================================================
def is_ready() -> bool:
    return _MEM[0] is not None


def cached_components(names: tuple[str, ...] = ("machine_guid", "board_uuid",
                                               "cpu_id", "disk_serial")) -> list[str]:
    """★ 只读缓存，绝不触发采集。GUI 渲染路径只能用这个。"""
    if _MEM[0] is None:
        return []
    return components(names)


def warm_up_async():
    """后台线程预热。App 初始化时第一件事就调它。"""
    with _LOCK:
        if _WARMING[0] or _MEM[0] is not None:
            return
        _WARMING[0] = True
    def _job():
        try:
            collect_raw()
        except Exception:
            pass
        finally:
            _WARMING[0] = False
    t = threading.Thread(target=_job, daemon=True)
    t.start()


def set_cache_file(path: str | Path):
    """改缓存文件位置（便携布局下跟 exe 放一起）。"""
    global _CACHE_FILE
    _CACHE_FILE = str(path)


def reset_cache():
    """清内存缓存（测试用）。"""
    _MEM[0] = None
