"""服务端测试：上报 / 台数统计 / 转卖线索。"""
import json
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from guardian.server import license_server as LS

R = []


def check(name, cond, detail=""):
    R.append((name, bool(cond), detail))
    print(("  [PASS] " if cond else "  [FAIL] ") + name
          + (f"  {detail}" if detail else ""))


tdir = Path(tempfile.mkdtemp(prefix="srv_"))
db = tdir / "license.db"
LS.db_init(db)

print("=" * 74)
print("S1 记录与台数判定")
print("=" * 74)
CODE = "TSTAPP-0G20-0083-AAAA-BBBB-CCCC-DD"
r1 = LS.record(CODE, "DEV-1", "1.0.0", "1.2.3.4", max_devices=1, db=db)
print(f"  第 1 台 → devices={r1['devices']} allowed={r1['allowed']} first={r1['first']}")
check("S1a 第 1 台允许", r1["allowed"] is True)
check("S1b 标记为新设备", r1["first"] is True)

r2 = LS.record(CODE, "DEV-2", "1.0.0", "1.2.3.5", max_devices=1, db=db)
print(f"  第 2 台 → devices={r2['devices']} allowed={r2['allowed']}")
check("S1c ★第 2 台被拒", r2["allowed"] is False)
check("S1d 统计到 2 台", r2["devices"] == 2)

r2b = LS.record(CODE, "DEV-2", "1.0.0", "1.2.3.5", max_devices=1, db=db)
check("S1e ★同一设备重复上报不新增", r2b["devices"] == 2 and r2b["first"] is False)

print()
print("=" * 74)
print("S2 不限台数")
print("=" * 74)
CODE2 = "TSTAPP-0G20-0083-EEEE-FFFF-GGGG-HH"
for i in range(5):
    r = LS.record(CODE2, f"DEVX-{i}", "1.0.0", "2.2.2.2", db=db)
    if not r["allowed"]:
        break
check("S2 不限台数 → 5 台都允许", r["allowed"] is True and r["devices"] == 5)

print()
print("=" * 74)
print("S3 转卖线索")
print("=" * 74)
s = LS.report_summary(db)
print(f"  总记录 {s['total']}  不同码 {s['distinct_codes']}  不同设备 {s['distinct_devices']}")
check("S3a 统计总数正确", s["total"] >= 6)
check("S3b ★发现一码多机", len(s["one_code_many"]) >= 1,
      f"{len(s['one_code_many'])} 个码用了多台")

CODE3 = "TSTAPP-0G1G-0081-III-JJJJ-KKKK-LL"
LS.record(CODE, "DEV-1", "1.0.0", "1.2.3.4", db=db)
LS.record(CODE3, "DEV-1", "1.0.0", "1.2.3.4", db=db)
s2 = LS.report_summary(db)
check("S3c ★发现一机多码（收集码行为）", len(s2["one_dev_many"]) >= 1,
      f"{len(s2['one_dev_many'])} 台设备用了多码")

print()
print("=" * 74)
print("S4 设备列表查询")
print("=" * 74)
devs = LS.devices_of_code(CODE, db)
print(f"  {CODE[:24]}… → {len(devs)} 台")
for d in devs:
    print(f"    {d['device_hash']}  {d['version']}  首次 {d['first_seen'][:16]}")
check("S4a 查到 2 台设备", len(devs) == 2)
check("S4b 带版本信息", all(d["version"] for d in devs))
check("S4c 不存在的码返回空", LS.devices_of_code("NOPE", db) == [])

print()
print("=" * 74)
print("S5 HTTP 服务")
print("=" * 74)
PORT = 3910
LS.DB_PATH = db
srv = LS.ThreadingHTTPServer(("127.0.0.1", PORT), LS.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
time.sleep(0.4)

BASE = f"http://127.0.0.1:{PORT}"


def get(p):
    with urllib.request.urlopen(BASE + p, timeout=8) as r:
        return r.status, json.loads(r.read().decode())


def post(p, data):
    req = urllib.request.Request(BASE + p, data=json.dumps(data).encode(),
                                 method="POST")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=8) as r:
        return r.status, json.loads(r.read().decode())


st, body = get("/health")
check("S5a /health", st == 200 and body.get("ok") is True)

st, body = post("/api/report", {"code": "TSTAPP-HTTP-TEST", "device": "DEVHTTP",
                                "version": "1.0.0", "max_devices": 1})
check("S5b POST /api/report", st == 200 and body.get("ok") is True,
      f"devices={body.get('devices')}")

st, body = get("/summary")
check("S5c GET /summary", st == 200 and "one_code_many" in body)

# 缺字段
try:
    post("/api/report", {"code": "X"})
    check("S5d 缺 device → 400", False)
except urllib.error.HTTPError as e:
    check("S5d 缺 device → 400", e.code == 400, str(e.code))

srv.shutdown()

print()
ok_n = sum(1 for _, p, _ in R if p)
print(f"RESULT: {'ALL PASS' if ok_n == len(R) else 'FAIL'} ({ok_n}/{len(R)})")
for nm, p, _ in R:
    if not p:
        print("  未通过: " + nm)
sys.exit(0 if ok_n == len(R) else 1)
