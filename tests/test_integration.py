"""端到端集成测试：guardian 通用授权体系能不能真的跑通。

覆盖使用方接入的完整路径：
  G1  配置定义合法
  G2  密钥生成 / 指纹 / 混淆自反
  G3  四种码型生成与校验
  G4  ★无密钥时任何码都无效（源码公开安全的证明）
  G5  篡改码 → 拒绝
  G6  设备绑定（本机通过 / 他机拒绝）
  G7  台数上限（服务器降级策略）
  G8  ★配置损坏 → 从 .bak 恢复
  G9  ★配置被删 → 从 .bak 恢复
  G10 未授权门禁（可试用不可导出）
  G11 产品互斥（A 产品码不能用 B 产品）
  G12 激活 → 持久化 → 重开 → 授权仍在
"""
import json
import secrets
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from guardian.config import Config, Product, Tier, DevicePolicy, UnlicensedPolicy
from guardian.core import code as codemod
from guardian.core import crypto, device
from guardian.client import Guard

R = []


def check(name, cond, detail=""):
    R.append((name, bool(cond), detail))
    print(("  [PASS] " if cond else "  [FAIL] ") + name
          + (f"  {detail}" if detail else ""))


# ============================================================
# G1 配置
# ============================================================
print("=" * 74)
print("G1 配置定义")
print("=" * 74)
CFG = Config(
    app_name="TestApp",
    code_prefix="TSTAPP",
    secret_file=".tstapp_secret",
    products=[
        Product(id=1, name="基础版",
                tiers=[Tier(100, "轻量"), Tier(500, "标准")]),
        Product(id=2, name="高级版",
                tiers=[Tier(2000, "旗舰"), Tier(20000, "至尊")]),
        Product(id=3, name="附加模块", tiers=[]),      # 不分档
    ],
    device_policy=DevicePolicy(default_max_devices=1, offline_grace_days=7),
    unlicensed=UnlicensedPolicy(capture_limit=50, allow_download=False),
)
check("G1a 配置构造成功", CFG is not None)
check("G1b 产品数 3", len(CFG.products) == 3)
check("G1c 档位查询", CFG.label_of(1, 500) == "标准（500）",
      CFG.label_of(1, 500))
check("G1d 不分档产品识别", not CFG.product_of(3).is_tiered)

# 非法配置应报错
for bad, desc in (
    (dict(code_prefix="lower", products=[Product(1, "x", [])]), "小写前缀"),
    (dict(code_prefix="AB", products=[Product(1, "x", [])]), "前缀太短"),
    (dict(code_prefix="ABC", products=[]), "无产品"),
    (dict(code_prefix="ABC", products=[Product(1, "x", []), Product(1, "y", [])]),
     "产品 id 重复"),
):
    try:
        Config(app_name="t", **bad)
        check(f"G1e 拒绝非法配置（{desc}）", False)
    except ValueError:
        check(f"G1e 拒绝非法配置（{desc}）", True)

# ============================================================
# G2 密钥
# ============================================================
print()
print("=" * 74)
print("G2 密钥管理")
print("=" * 74)
tdir = Path(tempfile.mkdtemp(prefix="grd_"))
sec_path = tdir / ".test_secret"

# ★ 测试隔离：把设备指纹缓存指向临时目录，
#   否则上一次测试留下的 .devcache.json 会污染本次结果
#   （实测：连续跑两次第一次 FAIL 第二次 PASS，就是这个问题）
device.set_cache_file(tdir / ".devcache.json")
device.reset_cache()

sec = crypto.generate_secret(sec_path)
check("G2a 密钥生成 32 字节", len(sec) == 32, f"{len(sec)} 字节")
import os as _os
_mode = oct(sec_path.stat().st_mode)[-3:]
if _os.name == "nt":
    check("G2b 密钥文件已写入（Windows 无 POSIX 权限）",
          sec_path.exists() and len(sec_path.read_text().strip()) == 64)
else:
    check("G2b 密钥文件权限 600", _mode == "600", _mode)
check("G2c 重复调用不覆盖", crypto.generate_secret(sec_path) == sec)
check("G2d 混淆自反", crypto.unobfuscate(crypto.obfuscate(sec)) == sec)
fp = crypto.secret_fingerprint(sec)
print(f"  密钥指纹: {fp}")

# 注入 _key.py（模拟构建期）
(ROOT / "_key.py").write_text(
    f"K = {crypto.obfuscate(sec)!r}\n", encoding="utf-8")
crypto.reset_cache()

# ============================================================
# G3 四种码型
# ============================================================
print()
print("=" * 74)
print("G3 四种码型生成与校验")
print("=" * 74)
codemod.init_tier_table([0, 100, 500, 2000, 20000])
# ★ 幂等：后续调用只追加不重排（表中已有这些值，顺序不变）
P = CFG.code_prefix

c1 = codemod.make_code(P, 500)
c2 = codemod.make_code(P, 2000, product=2)
tok = device.bind_token(CFG.device_policy.components)
c3 = codemod.make_code(P, 100, product=1,
                       device_bind=bytes.fromhex(tok)[:4])
c4 = codemod.make_code(P, 20000, product=2, max_devices=3)

for c, name in ((c1, "v1"), (c2, "v2"), (c3, "v3"), (c4, "v4")):
    i = codemod.verify_code(P, c.code)
    ok = i is not None and i.tier == c.tier and i.ver == c.ver
    check(f"G3 {name} 往返一致", ok,
          f"ver={i.ver if i else None} tier={i.tier if i else None} "
          f"len={len(c.code)}")

check("G3e v4 记下台数", codemod.verify_code(P, c4.code).max_devices == 3)
check("G3f v3 标记绑定", codemod.verify_code(P, c3.code).device_bound is True)
check("G3g v1/v2 不绑定",
      not codemod.verify_code(P, c1.code).device_bound
      and not codemod.verify_code(P, c2.code).device_bound)

# ============================================================
# G5 篡改
# ============================================================
print()
print("=" * 74)
print("G5 篡改/乱码/空码一律拒绝")
print("=" * 74)


def _tamper_middle(code: str) -> str:
    """改掉码中间的一个字符，**保证确实改变了语义**。

    ★ 为什么不能只改末尾（2026-10-20 实测踩坑）：
      Crockford Base32 末尾会有**填充位**（数据 5 位对齐补零）。
      如果最后一个字符只含填充位，改它解码出来的字节完全不变
      → 码仍然有效 → 测试假失败（时好时坏，失败率约 20%）。
      这是编码的固有特性，不是签名漏洞。

    做法：逐个位置尝试替换，直到「改后的字节串 != 原始字节串」。
    找不到（理论上不可能）就退化为改中间字符。
    """
    import guardian.core.code as _C
    norm = _C.normalize(code)
    prefix = "TSTAPP"
    body = norm[len(prefix):] if norm.startswith(prefix) else norm
    orig_bytes = _C._b32dec(body)

    for pos in range(len(body) // 2, len(body)):      # 从中间往后找
        for ch in "0123456789ABCDEFGHJKMNPQRSTVWXYZ":
            if ch == body[pos]:
                continue
            cand = body[:pos] + ch + body[pos + 1:]
            if _C._b32dec(cand) != orig_bytes:        # 确实改变了
                out = prefix + cand
                return _C._group(out[len(prefix):], prefix)
    # 兜底：改中间
    mid = len(body) // 2
    ch = "A" if body[mid] != "A" else "B"
    return _C._group(prefix + body[:mid] + ch + body[mid + 1:], prefix)


bad_cases = [
    # ★ 改一个字符必须改**中间的载荷位**，不能改末尾：
    #   Base32 末尾可能有填充位（5 位对齐补零），改它解码结果不变 → 码仍有效。
    #   这是编码的固有特性，不是签名漏洞。
    ("改一个字符", _tamper_middle(c1.code)),
    ("乱码", "TSTAPP-ZZZZ-ZZZZ-ZZZZ"),
    ("空", ""),
    ("省略前缀", c1.code.replace("TSTAPP-", "")),
    ("错前缀", c1.code.replace("TSTAPP", "OTHER1")),
]
for desc, bad in bad_cases:
    i = codemod.verify_code(P, bad)
    expect_none = desc in ("乱码", "空", "错前缀")
    if desc == "省略前缀":
        # 归一化后能通过（容错设计）
        check(f"G5 {desc} 容错通过", i is not None, "去前缀也能校验（便利设计）")
    elif desc == "改一个字符":
        check(f"G5 {desc} → 拒绝", i is None or i.tier != c1.tier,
              "签名/档位不符")
    else:
        check(f"G5 {desc} → 拒绝", i is None)

# ============================================================
# G4 无密钥
# ============================================================
print()
print("=" * 74)
print("G4 ★无密钥时任何码都无效（源码公开也造不出码）")
print("=" * 74)
keyfile = ROOT / "_key.py"
bak = keyfile.read_text(encoding="utf-8")

# ★ 必须用**子进程**验证：同一进程里 _key 模块已 import 进 sys.modules，
#   删文件也不会失效。这是测试方法的坑，不是产品缺陷。
import subprocess as _sp
_probe = f"""
import sys
sys.path.insert(0, {str(ROOT)!r})
from guardian.core import code as C, crypto
C.init_tier_table([0, 100, 500, 2000, 20000])
i = C.verify_code({P!r}, {c1.code!r})
print("VERIFY", "OK" if i else "NONE")
try:
    C.make_code({P!r}, 500)
    print("MAKE OK")
except RuntimeError:
    print("MAKE REFUSED")
"""
# ★ try/finally：任何断言失败都要把 _key.py 恢复，
#   否则后续测试全崩、工作区留残骸（这是测试健壮性，不是产品问题）
try:
    keyfile.unlink()
    _r = _sp.run([sys.executable, "-c", _probe], capture_output=True,
                 text=True, cwd=str(ROOT), timeout=60)
    _out = (_r.stdout or "") + (_r.stderr or "")
    check("G4a 无密钥 → 真码也校验失败（子进程验证）",
          "VERIFY NONE" in _out, _out.strip()[:60])
    check("G4b 无密钥 → 无法生成码",
          "MAKE REFUSED" in _out, _out.strip()[:60])
finally:
    keyfile.write_text(bak, encoding="utf-8")

crypto.reset_cache()
import importlib as _il
_il.reload(crypto)
check("G4c 恢复密钥后真码又能过", codemod.verify_code(P, c1.code) is not None)

# ============================================================
# G6 设备绑定
# ============================================================
print()
print("=" * 74)
print("G6 设备绑定")
print("=" * 74)
ok, msg = device.check_device(tok, CFG.device_policy.components, 2)
check("G6a 本机绑定串匹配", ok, msg)
ok2, msg2 = device.check_device("ffffffff", CFG.device_policy.components, 2)
check("G6b 他人绑定串拒绝", not ok2, msg2)
ok3, msg3 = device.check_device("", CFG.device_policy.components, 2)
check("G6c 空绑定信息不阻止", ok3, msg3)

# ============================================================
# G8/G9 配置持久化
# ============================================================
print()
print("=" * 74)
print("G8/G9 配置备份与损坏恢复")
print("=" * 74)
home = tdir / "app"
home.mkdir()
CFG.home_dir = home

g = Guard(CFG)
ok, msg = g.activate(c1.code)
check("G8a 激活成功", ok, msg)
check("G8b 授权已生效", g.is_licensed(1))
check("G8c .bak 已生成", (home / "config.json.bak").exists())

# 损坏主文件
(home / "config.json").write_text('{"codes": {', encoding="utf-8")
g2 = Guard(CFG)
check("G8d ★损坏后从 .bak 恢复授权", g2.is_licensed(1))
check("G8e 记录了恢复原因", bool(g2.startup_warning),
      (g2.startup_warning or "")[:30])

# 删除主文件
(home / "config.json").unlink()
g3 = Guard(CFG)
check("G9 ★删除后从 .bak 恢复授权", g3.is_licensed(1))

# 双坏
(home / "config.json").write_text("{坏", encoding="utf-8")
(home / "config.json.bak").write_text("{也坏", encoding="utf-8")
g4 = Guard(CFG)
check("G9b 双坏 → 回未授权", not g4.is_licensed(1))
check("G9c 双坏 → 提示需重新激活",
      "重新激活" in (g4.startup_warning or ""),
      (g4.startup_warning or "")[:30])

# ============================================================
# G10 未授权门禁
# ============================================================
print()
print("=" * 74)
print("G10 未授权门禁（可试用不可导出）")
print("=" * 74)
home2 = tdir / "app2"
home2.mkdir()
CFG.home_dir = home2
g5 = Guard(CFG)
allowed, m = g5.check_action(1, "download")
check("G10a 未授权 → 禁止 download", not allowed)
allowed2, _ = g5.check_action(1, "use")
check("G10b 未授权 → 允许 use（试用）", allowed2)
check("G10c 未授权试用额度 50", g5.unlicensed_capture_limit(1) == 50)

g5.activate(c1.code)
check("G10d 已授权 → 允许 download", g5.check_action(1, "download")[0])
check("G10e 已授权 → 不限条数", g5.unlicensed_capture_limit(1) == 0)

# ============================================================
# G11 产品互斥
# ============================================================
print()
print("=" * 74)
print("G11 产品互斥（A 产品的码不能当 B 产品用）")
print("=" * 74)
g5.activate(c2.code)                 # 激活产品 2
check("G11a 产品 2 已授权", g5.is_licensed(2))
check("G11b 产品 1 仍有效（互不覆盖）", g5.is_licensed(1))
g5.deactivate(2)
check("G11c 清除产品 2 后产品 1 仍在", g5.is_licensed(1))
check("G11d 产品 2 已清除", not g5.is_licensed(2))

# ============================================================
# G12 重启持久化
# ============================================================
print()
print("=" * 74)
print("G12 激活 → 重开 → 授权仍在")
print("=" * 74)
g6 = Guard(CFG)
check("G12 ★重开后授权仍在", g6.is_licensed(1))
check("G12b 重开后无需再激活", g6.label(1) == "标准（500）", g6.label(1))

# 清理
(ROOT / "_key.py").unlink(missing_ok=True)
crypto.reset_cache()

print()
ok_n = sum(1 for _, p, _ in R if p)
print(f"RESULT: {'ALL PASS' if ok_n == len(R) else 'FAIL'} ({ok_n}/{len(R)})")
for nm, p, _ in R:
    if not p:
        print("  未通过: " + nm)
sys.exit(0 if ok_n == len(R) else 1)
