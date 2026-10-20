"""guardian.core.crypto —— 密钥管理与会话签名。

设计要点（从 sphdl 实战沉淀）：

1. **密钥靠架构保护，不靠私有仓库**
   - 密钥文件（如 `.myapp_secret`）**绝不入库**，由 `.gitignore` 挡住
   - 构建时把密钥**混淆后注入**一个 `_key.py`（PyInstaller 打包进 exe）
   - 源码里没有密钥 → 别人拿到源码也造不出码
   - ★ 公开仓库也不怕：sphdl 已实测验证（源码 Public，泄露源码仍造不出码）

2. **混淆不是加密，只是防肉眼识别**
   - 用固定 mask 做 XOR（自反，`unobfuscate(obfuscate(x)) == x`）
   - 目标是让 exe 里 grep 不到明文密钥，不是抗逆向
   - 抗逆向靠 PyInstaller + 商业成本，不是靠这里

3. **管理口令单独存**
   - 发码后台的口令存在服务端 `.admin_token`（600 权限）
   - 与授权码签名密钥**分离**：口令泄漏不等于能造码
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from pathlib import Path
from typing import Optional

# 混淆 mask：固定 32 字节。改它 = 所有已打包的 exe 里的密钥都失效，
# 所以**项目定下来后不要改**（除非要强制所有客户端重新发版）。
_OBF_MASK = bytes.fromhex(
    "a7f3c91e5b2d8846f1a0c3d7e94b2f68"
    "3c5e8a1d7f4b9026e8c1a5d3f7b9e204"
)

_CACHE: list = [None]      # 单元素列表做缓存（避免模块级重绑定）


# ============================================================
# 密钥文件读写
# ============================================================
def load_secret(path: str | Path) -> Optional[bytes]:
    """从文件读密钥（hex 文本）。不存在/格式错 → None。"""
    try:
        raw = Path(path).read_text(encoding="utf-8").strip()
        if not raw:
            return None
        return bytes.fromhex(raw)
    except Exception:
        return None


def generate_secret(path: str | Path, *, force: bool = False) -> bytes:
    """生成新密钥并写入文件（32 字节 / 64 hex 字符）。

    ★ 已存在且 force=False 时**不覆盖** —— 覆盖等于让所有已售码失效。
    """
    p = Path(path)
    if p.exists() and not force:
        existing = load_secret(p)
        if existing:
            return existing
    secret = secrets.token_bytes(32)
    p.write_text(secret.hex() + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except Exception:
        pass
    return secret


def secret_fingerprint(secret: bytes) -> str:
    """密钥指纹（8 位 hex）—— 用于核对"客户端与服务端是不是同一套密钥"。

    ★ 部署后必须核对这个值，否则会出现"服务端发的码客户端不认"。
    """
    return hashlib.sha256(secret).hexdigest()[:16]


# ============================================================
# 混淆（构建期注入用）
# ============================================================
def obfuscate(secret: bytes) -> bytes:
    """把密钥变成不可肉眼识别的字节串。XOR 自反。"""
    return bytes(b ^ _OBF_MASK[i % len(_OBF_MASK)]
                 for i, b in enumerate(secret))


def unobfuscate(blob: bytes) -> bytes:
    """还原。与 obfuscate 完全对称（XOR 自反）。"""
    return bytes(b ^ _OBF_MASK[i % len(_OBF_MASK)]
                 for i, b in enumerate(blob))


def embed_key_module(secret: bytes, out_path: str | Path,
                     module_doc: str = "") -> Path:
    """把混淆后的密钥写成 Python 模块，供 PyInstaller 打包进 exe。

    生成的文件形如：
        # 构建期注入，绝不入库
        K = b'\\x12\\x34...'

    ★ 这个文件必须写进 .gitignore，且**不能**进交付包的可见目录
      （PyInstaller 会把它编译进 _internal，用户看不到源码）。
    """
    p = Path(out_path)
    doc = module_doc or "构建期注入的授权密钥。绝不入库。"
    p.write_text(
        f'"""{doc}"""\n'
        f"K = {obfuscate(secret)!r}\n",
        encoding="utf-8",
    )
    return p


def load_embedded_key(module_name: str = "_key") -> Optional[bytes]:
    """尝试导入构建期注入的密钥模块。没有则返回 None（源码运行场景）。

    ★ 返回 None 时**任何码都校验不通过** —— 这是故意的：
      源码泄漏场景下别人也造不出码。测试里要专门验证这一条。
    """
    if _CACHE[0] is not None:
        return _CACHE[0] or None
    try:
        mod = __import__(module_name, fromlist=["K"])
        blob = getattr(mod, "K", b"")
        _cache_val = unobfuscate(blob) or b""
    except Exception:
        _cache_val = b""
    _CACHE[0] = _cache_val
    return _cache_val or None


def reset_cache():
    """清缓存（测试用）。"""
    _CACHE[0] = None

def reset_key_cache():
    reset_cache()


# ============================================================
# 签名
# ============================================================
def sign(secret: bytes, prefix: bytes, payload: bytes) -> bytes:
    """HMAC-SHA256(secret, prefix + payload) 取前 N 字节。

    ★ prefix 按码型版本区分（b"APPv1" / b"APPv2" ...）
      —— 防跨版本签名互窜：v1 的签名无法冒充 v2。
    """
    return hmac.new(secret, prefix + payload, hashlib.sha256).digest()


def verify(secret: bytes, prefix: bytes, payload: bytes,
           mac: bytes, mac_len: int = 10) -> bool:
    """常量时间比对，防时序攻击。"""
    expect = sign(secret, prefix, payload)[:mac_len]
    return hmac.compare_digest(expect, mac[:mac_len])


def hash16(s: str) -> str:
    """SHA256 前 16 位（归一化 strip+upper）。

    ★ 客户端上报与服务端统计**必须用同一个函数**，
      否则用码算出的 hash 对不上上报记录（sphdl 踩过：查客户页永远显示"未激活"）。
    """
    return hashlib.sha256((s or "").strip().upper()
                          .encode("utf-8")).hexdigest()[:16]
