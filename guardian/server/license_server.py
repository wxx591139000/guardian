"""guardian.server.license_server —— 授权上报 / 台数统计 / 作废名单服务。

职责（只有四件事，保持极简）：
  ① 收客户端激活上报 → 记录「码 → 设备」关系
  ② 回答「这个码已用几台、是否超限」
  ③ 给作者侧提供转卖线索（一码多机 / 一机多码）
  ④ 回答「哪些码已作废」→ GET /api/revoked（客户端导出前/周期校验用）

设计要点（从 sphdl 实战）：
  · 存**哈希**不存明文：码和设备都做 SHA256 前 16 位
    泄漏了也无法还原，但仍可做唯一性比对
  · **超限也要入库**：否则作者永远只看到"刚好 N 台"，
    看不出谁用了 5 台。记录与判定分离。
  · 纯标准库（http.server + sqlite3），不引入依赖 → 部署零风险
  · 只监听 127.0.0.1，通过 Cloudflare 隧道对外

启动：
    python -m guardian.server.license_server --port 3010 \
        --db ./data/license.db --ledger ./data/licenses.jsonl
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DB_PATH = Path(os.environ.get("GUARDIAN_DB", "./data/license.db"))
LEDGER_PATH = Path(os.environ.get("GUARDIAN_LEDGER", "./data/licenses.jsonl"))
_LOCK = threading.Lock()


# ============================================================
# 存储
# ============================================================
def db_init(path: Path | None = None):
    p = Path(path) if path else DB_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    c.execute("""
        CREATE TABLE IF NOT EXISTS reports (
            code_hash   TEXT NOT NULL,
            device_hash TEXT NOT NULL,
            version     TEXT,
            ip24        TEXT,
            first_seen  TEXT NOT NULL,
            last_seen   TEXT NOT NULL,
            seen_count  INTEGER DEFAULT 1,
            PRIMARY KEY (code_hash, device_hash)
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_dev ON reports(device_hash)")
    # v1.1.0：被拦截回执（客户端命中作废并拦下时上报）
    c.execute("""
        CREATE TABLE IF NOT EXISTS blocks (
            code_hash   TEXT NOT NULL,
            device_hash TEXT NOT NULL,
            version     TEXT,
            reason      TEXT,
            first_seen  TEXT NOT NULL,
            last_seen   TEXT NOT NULL,
            seen_count  INTEGER DEFAULT 1,
            PRIMARY KEY (code_hash, device_hash, reason)
        )
    """)
    c.commit()
    c.close()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _ip24(addr: str) -> str:
    """IP 截断成 /24（IPv4）或 /64（IPv6），用于"是否同一网络"判断。"""
    try:
        if ":" in addr:
            parts = addr.split(":")
            return ":".join(parts[:4]) + "::"
        parts = addr.split(".")
        if len(parts) == 4:
            return ".".join(parts[:3]) + ".0"
    except Exception:
        pass
    return addr


def h16(s: str) -> str:
    """SHA256 前 16 位。★ 必须与客户端 crypto.hash16 完全一致。"""
    import hashlib
    return hashlib.sha256((s or "").strip().upper()
                          .encode("utf-8")).hexdigest()[:16]


def record(code: str, device: str, version: str = "", ip: str = "",
           max_devices: int = None, db: Path | None = None) -> dict:
    """记录一次上报，并返回是否超限。

    ★ 永远先入库再判定 —— 超限的设备也要记录，
      否则作者看到的数据会失真（永远"刚好 N 台"）。
    """
    ch, dh = h16(code), h16(device)
    ts = _now()
    i24 = _ip24(ip)
    p = Path(db) if db else DB_PATH

    with _LOCK:
        c = sqlite3.connect(p, timeout=10)
        try:
            row = c.execute(
                "SELECT seen_count FROM reports WHERE code_hash=? AND device_hash=?",
                (ch, dh)).fetchone()
            if row:
                c.execute("UPDATE reports SET last_seen=?, seen_count=seen_count+1, "
                          "version=? WHERE code_hash=? AND device_hash=?",
                          (ts, version, ch, dh))
                first = False
            else:
                c.execute("INSERT INTO reports (code_hash, device_hash, version, "
                          "ip24, first_seen, last_seen, seen_count) "
                          "VALUES (?,?,?,?,?,?,1)",
                          (ch, dh, version, i24, ts, ts))
                first = True
            c.commit()
            devices = [r[0] for r in c.execute(
                "SELECT DISTINCT device_hash FROM reports WHERE code_hash=?", (ch,))]
        finally:
            c.close()

    used = len(devices)
    allowed = True
    if max_devices and int(max_devices) > 0:
        allowed = used <= int(max_devices)

    return {"ok": True, "first": first, "devices": used,
            "allowed": allowed, "count": used}


def report_summary(db: Path | None = None) -> dict:
    """转卖线索汇总：一码多机 / 一机多码。"""
    p = Path(db) if db else DB_PATH
    if not p.exists():
        return {"error": "上报库不存在", "one_code_many": [], "one_dev_many": [],
                "total": 0}
    try:
        c = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
        rows = list(c.execute(
            "SELECT code_hash, device_hash, version, first_seen, last_seen, "
            "seen_count FROM reports"))
        c.close()
    except Exception as e:
        return {"error": f"读取失败: {e}", "one_code_many": [],
                "one_dev_many": [], "total": 0}

    by_code, by_dev = {}, {}
    for ch, dh, ver, fs, ls, cnt in rows:
        by_code.setdefault(ch, set()).add(dh)
        by_dev.setdefault(dh, set()).add(ch)

    return {
        "total": len(rows),
        "distinct_codes": len(by_code),
        "distinct_devices": len(by_dev),
        "one_code_many": [
            {"code_hash": k, "devices": len(v),
             "device_hashes": sorted(v)}
            for k, v in by_code.items() if len(v) > 1],
        "one_dev_many": [
            {"device_hash": k, "codes": len(v),
             "code_hashes": sorted(v)}
            for k, v in by_dev.items() if len(v) > 1],
    }


def devices_of_code(code: str, db: Path | None = None) -> list:
    """某码激活过哪些设备（发码后台"查客户"用）。"""
    p = Path(db) if db else DB_PATH
    if not p.exists():
        return []
    try:
        c = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
        rows = list(c.execute(
            "SELECT device_hash, version, first_seen, last_seen, seen_count "
            "FROM reports WHERE code_hash=? ORDER BY first_seen", (h16(code),)))
        c.close()
        return [{"device_hash": r[0], "version": r[1], "first_seen": r[2],
                 "last_seen": r[3], "seen_count": r[4]} for r in rows]
    except Exception:
        return []


# ============================================================
# 作废名单（来自发码台账的事件流）
# ============================================================
_VOID_REASONS = {
    "voided": "授权码已作废",
    "superseded": "授权码已换发（旧码失效）",
}


def revoked_from_ledger(ledger: Path | None = None) -> dict[str, str]:
    """从台账事件流算出「当前仍有效作废」的码 → 原因。

    规则与 admin_server._merged()/issue.status_of() 一致：
    取每个码**最后一条**状态事件（voided / restored / superseded）。
    """
    p = Path(ledger) if ledger else LEDGER_PATH
    if not p.exists():
        return {}
    status: dict[str, str] = {}
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except Exception:
        return {}
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        try:
            r = json.loads(ln)
        except Exception:
            continue
        ev = r.get("event")
        code = r.get("code")
        if code and ev in ("voided", "restored", "superseded"):
            status[str(code)] = ev
    return {code: _VOID_REASONS[st] for code, st in status.items()
            if st in _VOID_REASONS}


def record_block(code: str, device: str, version: str = "",
                 reason: str = "", db: Path | None = None) -> dict:
    """记录一次「客户端命中作废并拦截」的回执。失败不抛。"""
    ch, dh = h16(code), h16(device)
    ts = _now()
    p = Path(db) if db else DB_PATH
    try:
        with _LOCK:
            c = sqlite3.connect(p, timeout=10)
            try:
                row = c.execute(
                    "SELECT seen_count FROM blocks WHERE code_hash=? "
                    "AND device_hash=? AND reason=?", (ch, dh, reason)).fetchone()
                if row:
                    c.execute("UPDATE blocks SET last_seen=?, seen_count=seen_count+1, "
                              "version=? WHERE code_hash=? AND device_hash=? AND reason=?",
                              (ts, version, ch, dh, reason))
                else:
                    c.execute(
                        "INSERT INTO blocks (code_hash, device_hash, version, reason, "
                        "first_seen, last_seen, seen_count) VALUES (?,?,?,?,?,?,1)",
                        (ch, dh, version, reason, ts, ts))
                c.commit()
            finally:
                c.close()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def blocks_of_code(code: str, db: Path | None = None) -> list:
    """查某码的拦截回执（后台管理页用）。"""
    p = Path(db) if db else DB_PATH
    if not p.exists():
        return []
    try:
        c = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
        rows = list(c.execute(
            "SELECT device_hash, version, reason, first_seen, last_seen, seen_count "
            "FROM blocks WHERE code_hash=? ORDER BY last_seen DESC", (h16(code),)))
        c.close()
        return [{"device_hash": r[0], "version": r[1], "reason": r[2],
                 "first_seen": r[3], "last_seen": r[4], "seen_count": r[5]}
                for r in rows]
    except Exception:
        return []


# ============================================================
# HTTP 服务
# ============================================================
class Handler(BaseHTTPRequestHandler):
    server_version = "guardian/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (time.strftime("%H:%M:%S"),
                                        fmt % args))

    def _send(self, code: int, body: str, ctype="application/json", headers=None):
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path.startswith("/health"):
            return self._send(200, json.dumps({"ok": True}))
        if u.path.startswith("/summary"):
            return self._send(200, json.dumps(report_summary(), ensure_ascii=False))
        if u.path == "/api/revoked":
            # ★ 作废名单：?codes=A,B 时只返回被问到的码（减少信息暴露）
            #   必须 no-store：作废后不能让 CDN/浏览器缓存旧答案
            full = revoked_from_ledger()
            q = parse_qs(u.query)
            asked = q.get("codes", [""])[0]
            if asked:
                wanted = [c.strip() for c in asked.split(",") if c.strip()]
                items = [{"code": c, "reason": full[c]}
                         for c in wanted if c in full]
            else:
                items = [{"code": c, "reason": r} for c, r in full.items()]
            payload = {"ok": True, "revoked": items, "count": len(items)}
            return self._send(200, json.dumps(payload, ensure_ascii=False),
                              headers={"Cache-Control": "no-store"})
        return self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        u = urlparse(self.path)
        if u.path.startswith("/api/revoked_ack"):
            # ★ 客户端命中作废并拦截的回执（失败不影响客户端）
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception:
                return self._send(400, json.dumps({"error": "bad json"}))
            code = str(data.get("code") or "")[:256]
            device = str(data.get("device") or "")[:256]
            version = str(data.get("version") or "")[:32]
            reason = str(data.get("reason") or "")[:120]
            if not code:
                return self._send(400, json.dumps({"error": "code required"}))
            return self._send(200, json.dumps(
                record_block(code, device, version, reason), ensure_ascii=False))

        if not u.path.startswith("/api/report"):
            return self._send(404, json.dumps({"error": "not found"}))
        try:
            n = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return self._send(400, json.dumps({"error": "bad json"}))

        code = str(data.get("code") or "")[:256]
        device = str(data.get("device") or "")[:256]
        version = str(data.get("version") or "")[:32]
        md = data.get("max_devices")
        try:
            md = int(md) if md is not None else None
        except Exception:
            md = None

        if not code or not device:
            return self._send(400, json.dumps({"error": "code/device required"}))

        try:
            ip = self.client_address[0]
            res = record(code, device, version, ip, md)
            return self._send(200, json.dumps(res, ensure_ascii=False))
        except Exception as e:
            return self._send(200, json.dumps({"ok": False, "error": str(e)}))


def serve(port: int = 3010, bind: str = "127.0.0.1", db: Path | None = None,
          ledger: Path | None = None):
    if db:
        globals()["DB_PATH"] = Path(db)
    if ledger:
        globals()["LEDGER_PATH"] = Path(ledger)
    db_init(globals()["DB_PATH"])
    srv = ThreadingHTTPServer((bind, port), Handler)
    sys.stderr.write(f"guardian license server on http://{bind}:{port}\n")
    srv.serve_forever()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=3010)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--db", default=os.environ.get("GUARDIAN_DB", "./data/license.db"))
    ap.add_argument("--ledger",
                    default=os.environ.get("GUARDIAN_LEDGER", "./data/licenses.jsonl"))
    a = ap.parse_args()
    serve(a.port, a.bind, Path(a.db), Path(a.ledger))
