"""联网作废（吊销）与接入脚手架测试：R1–R9。

覆盖：
  R1 吊销接口地址推导（显式配置优先 / 由 report_endpoint 推导 / 不读环境变量）
  R2 服务端 /api/revoked：来自台账事件流（voided / restored / superseded）与 ?codes 过滤
  R3 客户端命中：按产品线隔离、档位真降、门禁拒绝
  R4 动作前即时校验：作废后无需等周期，check_action 当场拒绝
  R5 激活时校验：作废码直接拒绝激活
  R6 断网用未过期缓存仍拦；过期缓存 + 宽限内不误伤；超宽限离线只读（禁导出可试用）
  R7 拦截回执：客户端命中后上报，后台可查
  R8 脚手架：new 生成项目后能直接发码/导入
  R9 源码锁：作废接口地址不读环境变量
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from guardian.config import (Config, Product, Tier, DevicePolicy,
                             RevocationPolicy, UnlicensedPolicy)
from guardian.core import code as codemod, crypto, device
from guardian.client import Guard
from guardian.client import revocation as RVMOD
from guardian.server import license_server as LS

R = []


def check(name, cond, detail=""):
    R.append((name, bool(cond), detail))
    print(("  [PASS] " if cond else "  [FAIL] ") + name
          + (f"  {detail}" if detail else ""))


tdir = Path(tempfile.mkdtemp(prefix="rvk_"))
sec_path = tdir / ".rvk_secret"
secret = crypto.generate_secret(sec_path)

# 构建期密钥注入（与客户端发布一致）
keyfile = ROOT / "_key.py"
keyfile.write_text(
    f"K = {crypto.obfuscate(secret)!r}\n", encoding="utf-8")
crypto.reset_cache()

PRODUCTS = [
    Product(id=1, name="基础版",
            tiers=[Tier(100, "基础"), Tier(500, "专业")]),
    Product(id=2, name="高级版",
            tiers=[Tier(2000, "旗舰")]),
]


def make_cfg(home, report_endpoint="", **rvk_kw):
    rv = dict(auto_start=False, action_max_age_seconds=0,
              timeout_seconds=2.0, cache_ttl_seconds=6 * 3600,
              offline_grace_hours=72)
    rv.update(rvk_kw)
    return Config(
        app_name="RTest", code_prefix="RVKTST", secret_file=str(sec_path),
        products=PRODUCTS,
        device_policy=DevicePolicy(default_max_devices=None,
                                   offline_grace_days=7),
        unlicensed=UnlicensedPolicy(capture_limit=50, allow_download=False,
                                    allow_export=False),
        report_endpoint=report_endpoint,
        home_dir=Path(home),
        revocation=RevocationPolicy(**rv),
    )


def make(product, tier):
    vals = [0] + [t.value for p in PRODUCTS for t in p.tiers]
    codemod.init_tier_table(vals)
    return codemod.make_code("RVKTST", tier, product=product).code


def ledger_append(path, rec):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


# ============================================================
# R1 接口地址推导
# ============================================================
print("=" * 74)
print("R1 吊销接口地址推导")
print("=" * 74)
c = make_cfg(tdir / "h0", "https://license.example.com/api/report")
check("R1a 由 report_endpoint 推导 /api/revoked",
      RVMOD.derive_endpoint(c) == "https://license.example.com/api/revoked",
      RVMOD.derive_endpoint(c))
c = make_cfg(tdir / "h0", "https://license.example.com/api/report",
             endpoint="https://license.example.com/custom/revoked")
check("R1b 显式 endpoint 优先",
      RVMOD.derive_endpoint(c) == "https://license.example.com/custom/revoked")
c = make_cfg(tdir / "h0", "https://license.example.com")
check("R1c 无 /api/report 时兜底追加 /api/revoked",
      RVMOD.derive_endpoint(c) == "https://license.example.com/api/revoked",
      RVMOD.derive_endpoint(c))
c = make_cfg(tdir / "h0", "")
check("R1d 无服务端 → 不启用作废校验",
      RVMOD.derive_endpoint(c) == "" and not c.revocation_enabled())

# ============================================================
# R2 服务端 /api/revoked
# ============================================================
print()
print("=" * 74)
print("R2 服务端作废名单接口")
print("=" * 74)
ledger = tdir / "licenses.jsonl"
db = tdir / "license.db"
LS.db_init(db)
LS.LEDGER_PATH = ledger
LS.DB_PATH = db

ledger_append(ledger, {"code": "FAKE-1", "product": 1, "tier": 500,
                       "customer": "A", "issued": "2026-12-16 10:00:00"})
ledger_append(ledger, {"code": "FAKE-2", "product": 1, "tier": 500,
                       "customer": "B", "issued": "2026-12-16 10:00:01"})
ledger_append(ledger, {"code": "FAKE-3", "product": 2, "tier": 2000,
                       "customer": "C", "issued": "2026-12-16 10:00:02"})
ledger_append(ledger, {"event": "voided", "code": "FAKE-1",
                       "at": "2026-12-16 10:01:00"})
ledger_append(ledger, {"event": "superseded", "code": "FAKE-2",
                       "at": "2026-12-16 10:01:01"})
ledger_append(ledger, {"event": "voided", "code": "FAKE-3",
                       "at": "2026-12-16 10:01:02"})
ledger_append(ledger, {"event": "restored", "code": "FAKE-3",
                       "at": "2026-12-16 10:01:03"})

rev = LS.revoked_from_ledger(ledger)
check("R2a 作废码进入名单", rev.get("FAKE-1") == "授权码已作废", str(rev))
check("R2b 换发旧码进入名单", "FAKE-2" in rev and "换发" in rev["FAKE-2"])
check("R2c 恢复后的码不在名单", "FAKE-3" not in rev)

srv = LS.ThreadingHTTPServer(("127.0.0.1", 0), LS.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
time.sleep(0.3)
PORT = srv.server_address[1]
BASE = f"http://127.0.0.1:{PORT}"


def get_json(path):
    with urllib.request.urlopen(BASE + path, timeout=5) as r:
        return r.status, dict(r.headers), json.loads(r.read().decode())


st, hdr, body = get_json("/api/revoked")
check("R2d GET /api/revoked 返回 ok + 列表", st == 200 and body.get("ok") is True
      and isinstance(body.get("revoked"), list) and body["count"] >= 2,
      f"count={body.get('count')}")
check("R2e Cache-Control: no-store", "no-store" in (hdr.get("Cache-Control") or ""))
st, _h, body = get_json("/api/revoked?codes=FAKE-1,FAKE-3")
codes_got = {it["code"] for it in body.get("revoked", [])}
check("R2f ?codes= 只返回被问到的作废码", codes_got == {"FAKE-1"}, str(codes_got))

# ============================================================
# R3 客户端命中：按产品线隔离 + 档位真降
# ============================================================
print()
print("=" * 74)
print("R3 客户端命中：按产品线隔离、档位真降")
print("=" * 74)
code1 = make(1, 500)
code2 = make(2, 2000)
code3 = make(1, 100)
for cd, pid, tier in ((code1, 1, 500), (code2, 2, 2000), (code3, 1, 100)):
    ledger_append(ledger, {"code": cd, "product": pid, "tier": tier,
                           "customer": "客户", "issued": "2026-12-16 10:02:00"})

cfg1 = make_cfg(tdir / "home1", BASE + "/api/report")
g = Guard(cfg1)
ok1, m1 = g.activate(code1)
ok2, m2 = g.activate(code2)
check("R3a 动作前激活两枚有效码", ok1 and ok2, f"{m1} / {m2}")
check("R3b 两产品线均已授权", g.is_licensed(1) and g.is_licensed(2)
      and g.label(1) == "专业（500）", g.label(1))

ledger_append(ledger, {"event": "voided", "code": code1,
                       "at": "2026-12-16 10:03:00"})
hit_map = g.check_revocations()
check("R3c check_revocations 命中产品 1", hit_map.get(1) == "授权码已作废", str(hit_map))
check("R3d ★按产品线隔离：产品 2 不受影响", g.is_revoked(1) and not g.is_revoked(2))
check("R3e ★档位真降：产品 1 视为未授权", not g.is_licensed(1)
      and g.label(1) == "未授权（已作废）", g.label(1))
check("R3f 未授权策略随之生效（试用额度）",
      g.unlicensed_capture_limit(1) == 50)
check("R3g 产品 2 仍可导出", g.check_action(2, "export")[0] is True)
okd, msgd = g.check_action(1, "download")
check("R3h ★产品 1 下载被拒且说明原因", not okd and "作废" in msgd, msgd[:40])
check("R3i 产品 1 仍可试用（use）", g.check_action(1, "use")[0] is True)

# ============================================================
# R4 动作前即时校验（不等周期）
# ============================================================
print()
print("=" * 74)
print("R4 动作前即时校验")
print("=" * 74)
ledger_append(ledger, {"event": "restored", "code": code1,
                       "at": "2026-12-16 10:04:00"})
g.check_revocations()
check("R4a 恢复后授权回来", g.is_licensed(1) and g.check_action(1, "download")[0])
ledger_append(ledger, {"event": "voided", "code": code1,
                       "at": "2026-12-16 10:05:00"})
# 不显式调用 check_revocations，直接动作门禁 → 应即时校验并拒绝
okd2, msgd2 = g.check_action(1, "download")
check("R4b ★作废后 check_action 当场拦截（无需等 5 分钟周期）",
      not okd2 and "作废" in msgd2, msgd2[:36])

# ============================================================
# R5 激活时校验：作废码直接拒绝
# ============================================================
print()
print("=" * 74)
print("R5 激活时校验")
print("=" * 74)
ledger_append(ledger, {"event": "voided", "code": code3,
                       "at": "2026-12-16 10:06:00"})
cfg2 = make_cfg(tdir / "home2", BASE + "/api/report")
g2 = Guard(cfg2)
ok3, m3 = g2.activate(code3)
check("R5a ★作废码拒绝激活", not ok3 and "作废" in m3, m3[:40])
check("R5b 被拒后本地未落授权", not g2.is_licensed(1))

# ============================================================
# R6 断网：缓存仍拦 / 宽限内不误伤 / 超宽限只读
# ============================================================
print()
print("=" * 74)
print("R6 断网与离线宽限")
print("=" * 74)
code4 = make(2, 2000)
ledger_append(ledger, {"code": code4, "product": 2, "tier": 2000,
                       "customer": "客户D", "issued": "2026-12-16 10:07:00"})
home3 = tdir / "home3"
g3 = Guard(make_cfg(home3, BASE + "/api/report"))
ok4, m4 = g3.activate(code4)
check("R6a 激活 code4", ok4, m4)
ledger_append(ledger, {"event": "voided", "code": code4,
                       "at": "2026-12-16 10:08:00"})
g3.check_revocations()
check("R6b 命中并缓存作废", g3.is_revoked(2))

# 模拟断网：同一 home 但接口指向关闭端口（缓存文件按 home 存放）
DEAD = "http://127.0.0.1:1/api/report"
cfg3_dead = make_cfg(home3, DEAD)
g3d = Guard(cfg3_dead)
g3d.check_revocations()
check("R6c ★断网时用未过期缓存仍拦", g3d.is_revoked(2)
      and g3d.check_action(2, "download")[0] is False)

# 宽限内（缓存已过 6h TTL，但只过了 10h < 72h）→ 不因断网误伤正版
code5 = make(1, 500)
ledger_append(ledger, {"code": code5, "product": 1, "tier": 500,
                       "customer": "客户E", "issued": "2026-12-16 10:09:00"})
home4 = tdir / "home4"
g4 = Guard(make_cfg(home4, BASE + "/api/report"))
ok5, m5 = g4.activate(code5)
check("R6d 激活 code5", ok5, m5)
cache4 = home4 / RVMOD.CACHE_NAME
cache4.write_text(json.dumps({
    "ts": int(time.time() - 10 * 3600), "verified": True, "codes": {}
}), encoding="utf-8")
cfg4_dead = make_cfg(home4, DEAD)
g4d = Guard(cfg4_dead)
ok_dl, msg_dl = g4d.check_action(1, "download")
check("R6e 断网 10h（宽限内）→ 不误伤，仍允许导出", ok_dl is True, msg_dl[:40])

# 超宽限（73h 未成功校验）→ 禁导出、可试用
cache4.write_text(json.dumps({
    "ts": int(time.time() - 73 * 3600), "verified": True, "codes": {}
}), encoding="utf-8")
g4e = Guard(cfg4_dead)
ok_dl2, msg_dl2 = g4e.check_action(1, "download")
ok_use2, _ = g4e.check_action(1, "use")
check("R6f ★超 72h 未校验 → 禁止导出", not ok_dl2 and "联网验证" in msg_dl2,
      msg_dl2[:30])
check("R6g 超宽限仍允许试用（use）", ok_use2 is True)
check("R6h 超宽限仍视为已授权（不是作废）", g4e.is_licensed(1) is True)

# ============================================================
# R7 拦截回执
# ============================================================
print()
print("=" * 74)
print("R7 拦截回执")
print("=" * 74)
blks = []
deadline = time.time() + 4
while time.time() < deadline:
    blks = LS.blocks_of_code(code1, db)
    if blks:
        break
    time.sleep(0.2)
check("R7a ★客户端拦截后上报回执", len(blks) >= 1,
      f"{blks[0] if blks else ''}")
check("R7b 回执带原因", bool(blks) and "作废" in (blks[0].get("reason") or ""))

# ============================================================
# R8 脚手架
# ============================================================
print()
print("=" * 74)
print("R8 新项目脚手架（拿过去改配置就能用）")
print("=" * 74)
proj = tdir / "my_new_tool"
from guardian.tools import scaffold
rc = scaffold.create_project(proj, "我的新工具", "NEWTST")
check("R8a create_project 成功", rc == 0)
check("R8b 生成配置/密钥/库/示例",
      (proj / "my_new_tool_config.py").exists()
      and (proj / ".my_new_tool_secret").exists()
      and (proj / "guardian" / "client" / "guard.py").exists()
      and (proj / "example_guard.py").exists()
      and (proj / ".gitignore").exists())

env = dict(os.environ)
env.pop("PYTHONPATH", None)
p = subprocess.run([sys.executable, "-c",
                    "from my_new_tool_config import CFG; print(CFG.code_prefix)"],
                   cwd=str(proj), capture_output=True, text=True, env=env, timeout=60)
check("R8c 生成的项目可直接导入配置", p.returncode == 0
      and "NEWTST" in p.stdout, (p.stderr or "")[-120:])

p = subprocess.run([sys.executable, "-m", "guardian.tools.issue", "gen",
                    "--product", "1", "--tier", "100", "--customer", "测试"],
                   cwd=str(proj), capture_output=True, text=True, env=env, timeout=60)
led = proj / "data" / "licenses.jsonl"
check("R8d 生成的项目可直接发码并记账",
      p.returncode == 0 and led.exists()
      and "NEWTST-" in p.stdout, (p.stderr or p.stdout)[-120:])

# ============================================================
# R9 源码锁：接口地址不读环境变量
# ============================================================
print()
print("=" * 74)
print("R9 源码锁")
print("=" * 74)
rv_src = (ROOT / "guardian" / "client" / "revocation.py").read_text(encoding="utf-8")
check("R9a ★吊销模块不读环境变量（不可被环境变量劫持接口）",
      "environ" not in rv_src and "getenv" not in rv_src)

# ============================================================
# 收尾
# ============================================================
srv.shutdown()
keyfile.unlink(missing_ok=True)
crypto.reset_cache()

print()
ok_n = sum(1 for _, p, _ in R if p)
print(f"RESULT: {'ALL PASS' if ok_n == len(R) else 'FAIL'} ({ok_n}/{len(R)})")
for nm, p, _ in R:
    if not p:
        print("  未通过: " + nm)
sys.exit(0 if ok_n == len(R) else 1)
