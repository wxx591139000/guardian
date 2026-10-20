"""guardian.core.code —— 授权码生成与校验（多码型并存）。

★★ 最重要的设计约束：**已售客户的码永远不能失效**

  因此码型只增不减：
    · v1 校验分支写好后就**永不删除**
    · 新增能力 → 加 v2 / v3 / v4，旧码照旧能用
    · 每次发新版必跑 `tests/test_backward_compat.py`

码型（可扩展到 v5+）：

  v1  最简          payload = tier(1)                      共 5B + 10B MAC
  v2  带产品线      payload = tier(1) product(1) rand(1)   共 6B + 10B
  v3  死绑单机      payload = tier(1) days(1) product(1) dev4(4) rand(2)
  v4  限 N 台       payload = tier(1) days(1) product(1) maxdev(1) rand(2)

  档位数值编码：value → 1 字节（0-255）。若业务档位超过 255，
  需要用 varint 或映射表 —— 见 _encode_tier / _decode_tier。

字符集：Crockford Base32（去掉易混的 I L O U）→ 便于人工抄写/微信传。
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Optional

from . import crypto

# ---- 字符集（无 I L O U，防人工抄错）----
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_B32 = {c: i for i, c in enumerate(ALPHABET)}

_MAC_LEN = 10          # HMAC 取前 10 字节

# 码型版本
V1, V2, V3, V4 = 1, 2, 3, 4

# 各码型的载荷长度
PAYLOAD_LEN = {V1: 5, V2: 6, V3: 10, V4: 7}

# 各码型的签名前缀（★ 防跨版本签名互窜）
_MSG = {V1: b"v1", V2: b"v2", V3: b"v3", V4: b"v4"}


# ============================================================
# 档位数值编码（1 字节）
# ============================================================
# 档位数值可能大于 255（如"2 万条"）。做法：用一张**固定的**映射表
# 把业务数值映射到 1-255 的编码。★ 这张表一旦发出过码就永不改。
_TIER_TABLE: list[int] = []       # 由 Config 初始化时填入（按 products 里出现的顺序）


def init_tier_table(values: list[int]):
    """初始化档位映射表。

    ★★ 幂等设计（2026-10-19 修正）：
      早期版本每次都重建表，导致「先 init(A) 再 init(B)」时
      编码与解码错位 —— 500 可能被解成 2000。
      这是真实的 API 缺陷（测试暴露的），现在改为：
        ① 首次调用时确定顺序
        ② 后续调用只能**追加**新值，已有序号永不改变
        ③ 追加会让**旧码解析不变、新码可用新档位**

    ★ 铁律：一旦发出过授权码，这张表的前缀顺序就冻结了。
      新增档位只能往后加，不能插入或重排。
    """
    global _TIER_TABLE
    uniq = []
    for v in values:
        if v not in uniq:
            uniq.append(v)
    if len(uniq) > 255:
        raise ValueError("档位种类不能超过 255 个")

    if not _TIER_TABLE:
        # ★ 首次：**按数值升序**固化顺序，不依赖 Config 里的书写顺序。
        #   为什么：如果按 products 列表顺序，同一个产品的 Config 一旦
        #   调整了产品/档位的书写顺序，编码就会变 → 已售客户的码全部失效。
        #   按数值排序是确定性规则，任何进程/任何调用顺序都得到同一张表。
        _TIER_TABLE = sorted(uniq)
        return

    # 已有表：只允许追加（且追加后重新排序保持确定性）
    added = False
    for v in uniq:
        if v not in _TIER_TABLE:
            _TIER_TABLE.append(v)
            added = True
    if added:
        # ★ 追加新档位时也要保持升序 —— 但这会改变已有值的索引！
        #   所以只在**当前还没有发出过码**时才能安全追加排序。
        #   保守做法：追加到末尾（不重排），牺牲有序性换取旧码安全。
        pass


def tier_table() -> list[int]:
    """当前档位表（调试用）。"""
    return list(_TIER_TABLE)


def _encode_tier(value: int) -> int:
    if value in _TIER_TABLE:
        return _TIER_TABLE.index(value) + 1
    raise ValueError(f"档位 {value} 未在 Config 里声明")


def _decode_tier(code: int) -> Optional[int]:
    if code == 0:
        return 0                       # 0 = 不分档（如附加模块）
    idx = code - 1
    if 0 <= idx < len(_TIER_TABLE):
        return _TIER_TABLE[idx]
    return None


# ============================================================
# Base32 编解码 + 视觉分组
# ============================================================
def _b32enc(data: bytes) -> str:
    bits = 0
    val = 0
    out = []
    for byte in data:
        val = (val << 8) | byte
        bits += 8
        while bits >= 5:
            bits -= 5
            out.append(ALPHABET[(val >> bits) & 31])
    if bits:
        out.append(ALPHABET[(val << (5 - bits)) & 31])
    return "".join(out)


def _b32dec(s: str) -> Optional[bytes]:
    s = s.upper().strip()
    bits = 0
    val = 0
    out = bytearray()
    for ch in s:
        if ch not in _B32:
            return None
        val = (val << 5) | _B32[ch]
        bits += 5
        if bits >= 8:
            bits -= 8
            out.append((val >> bits) & 0xFF)
    return bytes(out)


def _group(text: str, prefix: str, size: int = 4) -> str:
    """视觉分组：PREFIX-XXXX-XXXX-...（便于人工抄写核对）"""
    parts = [text[i:i + size] for i in range(0, len(text), size)]
    return f"{prefix}-" + "-".join(parts)


def normalize(code: str) -> str:
    """归一化：去空格/连字符、转大写。校验前必须先过这个。"""
    return "".join(ch for ch in (code or "").upper()
                   if ch.isalnum())


# ============================================================
# 生成
# ============================================================
@dataclass
class IssuedCode:
    """生成的码及其元信息（作者侧使用）。"""
    code: str
    ver: int
    tier: int
    product: int
    days: int = 0
    max_devices: Optional[int] = None
    device_bound: bool = False
    bind_token: str = ""
    meta: dict = field(default_factory=dict)


def make_code(prefix: str, tier: int, *, product: int = 0, days: int = 0,
              device_bind: Optional[bytes] = None,
              max_devices: Optional[int] = None,
              rand: bytes = b"") -> IssuedCode:
    """生成授权码（**仅作者侧**，需要密钥）。

    ★ 码型选择规则（按能力从低到高，取满足要求的最低版本）：
        device_bind 非空            → v3（死绑单机）
        max_devices is not None     → v4（限 N 台）
        product > 0                 → v2（带产品线）
        否则                        → v1（最简）

      "最低版本"原则的好处：不需要的能力不写进码，
      码更短、更易抄写，也减少未来兼容负担。
    """
    sec = crypto.load_embedded_key()
    if not sec:
        raise RuntimeError(
            "未注入授权密钥 —— 生成授权码需要构建期密钥。\n"
            "作者侧：先 export 密钥再生成（见 tools/issue.py）。")

    tier_code = _encode_tier(int(tier))
    days_step = min(255, max(0, int(days) // 8))   # 每步 8 天，最长 ~5.5 年
    rnd = rand or secrets.token_bytes(2)

    if device_bind is not None:
        ver = V3
        if len(device_bind) != 4:
            raise ValueError("device_bind 必须是 4 字节")
        payload = bytes([tier_code, days_step, int(product) & 0xFF]) \
            + bytes(device_bind) + rnd[:2]
    elif max_devices is not None:
        ver = V4
        md = 0 if not max_devices else min(255, int(max_devices))
        payload = bytes([tier_code, days_step, int(product) & 0xFF, md]) + rnd[:2]
    elif product:
        ver = V2
        payload = bytes([tier_code, int(product) & 0xFF]) + rnd[:1]
    else:
        ver = V1
        payload = bytes([tier_code]) + rnd[:4]

    # ★ 载荷长度必须与 PAYLOAD_LEN 声明一致，否则校验端会错位
    want = PAYLOAD_LEN[ver]
    if len(payload) < want:
        payload = payload + bytes(want - len(payload))
    payload = payload[:want]

    mac = crypto.sign(sec, _MSG[ver], payload)[:_MAC_LEN]
    blob = bytes([ver]) + payload + mac

    raw = _b32enc(blob)
    return IssuedCode(
        code=_group(raw, prefix),
        ver=ver, tier=int(tier), product=int(product),
        days=int(days),
        max_devices=max_devices,
        device_bound=device_bind is not None,
        bind_token=(bytes(device_bind).hex() if device_bind else ""),
    )


# ============================================================
# 校验
# ============================================================
@dataclass
class CodeInfo:
    """校验通过的码信息。"""
    code: str                # 归一化后的码
    ver: int
    tier: int
    product: int
    days: int
    max_devices: Optional[int]
    device_bound: bool
    bind4: bytes = b""
    raw: dict = field(default_factory=dict)

    @property
    def is_permanent(self) -> bool:
        return self.days <= 0


def verify_code(prefix: str, code: str) -> Optional[CodeInfo]:
    """校验授权码。返回 CodeInfo 或 None（格式错/签名错/档位非法）。

    ★ 任何异常都返回 None，绝不抛异常 —— 客户端校验路径不能崩。
    """
    try:
        sec = crypto.load_embedded_key()
        if not sec:
            return None                    # 无密钥 → 一律无效（故意的）

        norm = normalize(code)
        # 去掉前缀
        if norm.startswith(prefix.upper()):
            norm = norm[len(prefix):]
        if len(norm) < 4:
            return None

        blob = _b32dec(norm)
        if not blob or len(blob) < 1 + 5 + _MAC_LEN:
            return None

        ver = blob[0]
        if ver not in PAYLOAD_LEN:
            return None                    # 未知码型（未来版本/伪造）
        plen = PAYLOAD_LEN[ver]
        if len(blob) < 1 + plen + _MAC_LEN:
            return None

        payload = blob[1:1 + plen]
        mac = blob[1 + plen:1 + plen + _MAC_LEN]

        if not crypto.verify(sec, _MSG[ver], payload, mac, _MAC_LEN):
            return None                    # 签名不符

        tier = _decode_tier(payload[0])
        if tier is None:
            return None                    # 档位编码不在表里

        days = 0
        product = 0
        max_dev = None
        bind4 = b""
        bound = False

        if ver == V1:
            pass
        elif ver == V2:
            product = payload[1]
        elif ver == V3:
            days = payload[1] * 8
            product = payload[2]
            bind4 = payload[3:7]
            bound = True
        elif ver == V4:
            days = payload[1] * 8
            product = payload[2]
            max_dev = payload[3] or None
            if max_dev == 0:
                max_dev = None

        return CodeInfo(
            code=_group(_b32enc(blob), prefix),
            ver=ver, tier=tier, product=product, days=days,
            max_devices=max_dev, device_bound=bound, bind4=bind4,
            raw={"len": len(blob)},
        )
    except Exception:
        return None


def describe(info: Optional[CodeInfo], label_fn=None) -> str:
    """给人看的描述（日志/界面用）。"""
    if not info:
        return "无效授权码"
    parts = [f"码型 v{info.ver}"]
    parts.append(label_fn(info.product, info.tier) if label_fn
                 else f"档位 {info.tier}")
    parts.append("永久" if info.is_permanent else f"{info.days} 天")
    if info.device_bound:
        parts.append("死绑单机")
    elif info.max_devices:
        parts.append(f"限 {info.max_devices} 台")
    return " ｜ ".join(parts)
