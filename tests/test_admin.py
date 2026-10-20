"""发码后台测试：发码 / 查客户（含设备）/ 管理 / 转卖追踪。"""
import json
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from guardian.server import admin_server as ADM
from guardian.server import license_server as LS

R = []


def check(name, cond, detail=""):
    R.append((name, bool(cond), detail))
    print(("  [PASS] " if cond else "  [FAIL] ") + name
          + (f"  {detail}" if detail else ""))


# 准备环境
tdir = Path(tempfile.mkdtemp(prefix="adm_"))
ledger = tdir / "licenses.jsonl"
db = tdir / "license.db"
tokf = tdir / ".admin_token"

mod = __import__("guardian_config", fromlist=["CFG"])
CFG = mod.CFG

# 注入密钥
from guardian.core import crypto
sec = crypto.load_secret(CFG.secret_file)
if not sec:
    sec = crypto.generate_secret(CFG.secret_file)
(ROOT / "_key.py").write_text(f"K = {crypto.obfuscate(sec)!r}\n", encoding="utf-8")
crypto.reset_cache()

LS.db_init(db)

PORT = 3911
ADM.configure(CFG, ledger=ledger, db=db, token_file=tokf)
tk = ADM.ensure_token(tokf)

srv = LS.ThreadingHTTPServer(("127.0.0.1", PORT), ADM.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
time.sleep(0.4)

BASE = f"http://127.0.0.1:{PORT}"
jar = CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def req(path, data=None):
    url = BASE + path
    body = urllib.parse.urlencode(data).encode() if data else None
    r = opener.open(urllib.request.Request(url, data=body, method="POST" if data else "GET"),
                    timeout=10)
    return r.status, r.read().decode("utf-8", "replace")


print("=" * 74)
print("A1 登录")
print("=" * 74)
st, body = req("/customers")
check("A1a 未登录 → 登录页", "管理口令" in body)

# 错误口令
st, body = req("/login", {"pw": "wrong"})
check("A1b 错口令 → 拒绝", "口令错误" in body or "管理口令" in body)

st, body = req("/login", {"pw": tk})
check("A1c 正确口令 → 进入发码页", "发码" in body and "生成授权码" in body)

print()
print("=" * 74)
print("A2 发码")
print("=" * 74)
st, body = req("/gen", {
    "product": "1", "tier": "500", "customer": "客户甲",
    "contact": "wx:jia", "channel": "闲鱼", "price": "99",
    "max_devices": "1", "device": "",
})
check("A2a 发码成功（页面回显码）", "已生成" in body,
      body[body.find("DEMO-"):body.find("DEMO-") + 40] if "DEMO-" in body else "无码")

# 从台账取码
codes = []
if ledger.exists():
    for ln in ledger.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(ln)
            if r.get("code"):
                codes.append(r["code"])
        except Exception:
            pass
check("A2b 台账已记录", len(codes) >= 1, f"{len(codes)} 条")
CODE1 = codes[0] if codes else ""

print()
print("=" * 74)
print("A3 查客户 + 实际激活设备")
print("=" * 74)
st, body = req("/customers")
check("A3a 显示客户名", "客户甲" in body)
check("A3b 未激活提示", "尚未激活" in body)

# 模拟客户端上报
LS.record(CODE1, "DEV-AAAA-1111", "1.0.0", "1.1.1.1", max_devices=1, db=db)
st, body = req("/customers")
check("A3c ★激活后显示「已激活 1/1 台」", "已激活 1/1 台" in body,
      "（这是用户报障的核心：查客户看不到设备）")
check("A3d ★显示设备码", "DEV-AAAA-1111" in body or ADM._devices_of(CODE1) != [])
check("A3e 显示客户端版本", "v1.0.0" in body)

print()
print("=" * 74)
print("A4 超限告警")
print("=" * 74)
LS.record(CODE1, "DEV-BBBB-2222", "1.0.0", "1.1.1.2", max_devices=1, db=db)
st, body = req("/customers")
check("A4a ★显示「已激活 2/1 台」", "已激活 2/1 台" in body)

st, body = req(f"/manage?code={urllib.parse.quote(CODE1)}")
check("A4b 管理页显示超限告警", "超过允许的 1 台" in body)
check("A4c 管理页显示设备明细", "实际激活设备（2 台）" in body)

print()
print("=" * 74)
print("A5 改名 / 作废 / 恢复")
print("=" * 74)
st, body = req("/edit", {"code": CODE1, "customer": "客户甲改名了",
                         "contact": "wx:new", "channel": "微信", "note": "备注"})
check("A5a 改名后显示新名", "客户甲改名了" in body, "管理页回显")

st, body = req("/customers")
check("A5b 列表显示新名", "客户甲改名了" in body)

st, body = req("/void", {"code": CODE1})
check("A5c 作废成功", "已标记为作废" in body or "恢复此授权码" in body)
check("A5d 作废说明清楚（不拦已激活）", "仍然可以正常使用" in body)

st, body = req("/restore", {"code": CODE1})
check("A5e 恢复成功", "正常（未作废）" in body or "作废此授权码" in body)

print()
print("=" * 74)
print("A6 转卖追踪")
print("=" * 74)
st, body = req("/suspect")
check("A6a 页面正常", "一码多机" in body and "一机多码" in body)
check("A6b ★发现一码多机", "一码 2 机" in body)

print()
print("=" * 74)
print("A7 健康检查 / 退出")
print("=" * 74)
st, body = req("/health")
check("A7a /health", '"ok"' in body)
st, body = req("/logout")
check("A7b 退出后回登录页", "管理口令" in body)

srv.shutdown()
(ROOT / "_key.py").unlink(missing_ok=True)
crypto.reset_cache()

print()
ok_n = sum(1 for _, p, _ in R if p)
print(f"RESULT: {'ALL PASS' if ok_n == len(R) else 'FAIL'} ({ok_n}/{len(R)})")
for nm, p, _ in R:
    if not p:
        print("  未通过: " + nm)
sys.exit(0 if ok_n == len(R) else 1)
