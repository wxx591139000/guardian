"""guardian.server.admin_server —— 手机可用的发码后台。

为什么要有它（sphdl 实战结论）：
  卖家常在手机上接单，人不在电脑旁。所以发码必须**手机浏览器就能用**，
  不能依赖"作者电脑开机"。

设计：
  · 纯标准库 http.server（零依赖，部署风险最低）
  · 全站需登录（口令存 .admin_token，600 权限）
  · 页面极简，手机竖屏可读（viewport + 大按钮）
  · 数据：台账 jsonl（发码记录）+ 上报库 sqlite（激活情况）

页面：
  /            发码
  /customers   查客户（含**实际激活设备与版本**）
  /suspect     转卖追踪（一码多机 / 一机多码）
  /manage      管理单个客户（改档/改名/作废/恢复）

启动：
    python -m guardian.server.admin_server --port 3011 \
        --token-file .admin_token --ledger ./data/licenses.jsonl \
        --db ./data/license.db
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SESSION: dict[str, float] = {}
SESSION_TTL = 7 * 86400

# 运行期可被 configure() 覆盖
TOKEN_FILE = Path(os.environ.get("GUARDIAN_TOKEN", "./data/.admin_token"))
LEDGER = Path(os.environ.get("GUARDIAN_LEDGER", "./data/licenses.jsonl"))
LIC_DB = Path(os.environ.get("GUARDIAN_DB", "./data/license.db"))

_CFG = None       # 使用方 Config（页面里显示产品/档位用）

CSS = """
*{box-sizing:border-box}
body{font-family:-apple-system,'Segoe UI','Microsoft YaHei',sans-serif;
  margin:0;padding:12px;background:#f5f6f8;color:#222;font-size:15px;
  max-width:760px;margin:0 auto}
h1{font-size:19px;margin:6px 0 14px}
h3{font-size:16px;margin:0 0 10px}
.card{background:#fff;border-radius:12px;padding:14px;margin-bottom:12px;
  box-shadow:0 1px 3px rgba(0,0,0,.08)}
label{display:block;font-size:13px;color:#555;margin:10px 0 4px}
input,select{width:100%;padding:11px;border:1px solid #cfd4da;border-radius:9px;
  font-size:15px;background:#fff}
button{padding:12px 18px;border:0;border-radius:9px;background:#1e3a5f;
  color:#fff;font-size:15px;margin-top:12px;width:100%;cursor:pointer}
button:active{opacity:.8}
a{color:#1e3a5f}
.nav{display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap}
.nav a{padding:8px 14px;background:#fff;border-radius:20px;text-decoration:none;
  font-size:14px;box-shadow:0 1px 2px rgba(0,0,0,.06)}
.nav a.on{background:#1e3a5f;color:#fff}
.item{border-bottom:1px solid #eee;padding:11px 0}
.item:last-child{border-bottom:0}
.meta{font-size:12.5px;color:#777;line-height:1.7}
.mono{font-family:Consolas,monospace;font-size:12.5px;word-break:break-all}
.tag{display:inline-block;padding:2px 8px;border-radius:10px;font-size:12px;
  background:#eef2f7;margin:3px 4px 0 0}
.tag.green{background:#e6f5ea;color:#17703a}
.tag.red{background:#fdeaea;color:#a01414}
.err{background:#fdeaea;color:#a01414;padding:9px;border-radius:8px;
  margin-bottom:10px;font-size:14px}
.ok{background:#e6f5ea;color:#17703a;padding:9px;border-radius:8px;
  margin-bottom:10px}
.warn{background:#fff5e6;color:#8a4b00;padding:9px;border-radius:8px;
  margin-bottom:10px}
code{background:#f0f2f5;padding:2px 6px;border-radius:5px;font-size:13px}
"""


def _page(title: str, body: str, nav: str = "") -> str:
    return f"""<!doctype html><html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>{CSS}</style></head><body>
{nav}{body}</body></html>"""


def _nav(active: str) -> str:
    items = [("/", "发码"), ("/customers", "查客户"), ("/suspect", "转卖追踪")]
    out = []
    for href, name in items:
        on = " on" if href == active else ""
        out.append(f'<a class="{on.strip()}" href="{href}">{name}</a>')
    return f'<div class="nav">{"".join(out)}' \
           f'<a href="/logout">退出</a></div>'


# ============================================================
# 数据访问
# ============================================================
def _ledger_rows() -> list:
    if not LEDGER.exists():
        return []
    out = []
    for ln in LEDGER.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            out.append(json.loads(ln))
        except Exception:
            continue
    return out


def _merged() -> list:
    """事件流 → 当前客户状态（三个归并函数之一，缺一不可）。"""
    rows = _ledger_rows()
    base, edits, stat = {}, {}, {}
    for r in rows:
        ev = r.get("event")
        if ev == "customer_edit":
            edits[r.get("code", "")] = r
        elif ev in ("voided", "restored", "superseded"):
            stat[r.get("code", "")] = ev
        elif r.get("code"):
            base[r["code"]] = dict(r)
    out = []
    for code, b in base.items():
        e = edits.get(code)
        if e:
            for k in ("customer", "contact", "channel", "note"):
                if e.get(k) is not None:
                    b[k] = e[k]
        st = stat.get(code)
        b["_voided"] = (st == "voided")
        b["_status"] = st or "active"
        out.append(b)
    out.sort(key=lambda r: r.get("issued", ""), reverse=True)
    return out


def _devices_of(code: str) -> list:
    """查某码的实际激活设备（★ 打通上报库）。

    ★ 这是用户报障过的问题：「查客户看不到激活的设备码」。
      根因是两套数据源各查各的 —— 台账里 device 是发码时手填的，
      真实激活设备在上报库。必须在这里关联起来。
    """
    try:
        from guardian.server import license_server as LS
        return LS.devices_of_code(code, LIC_DB)
    except Exception:
        return []


def _summary() -> dict:
    try:
        from guardian.server import license_server as LS
        return LS.report_summary(LIC_DB)
    except Exception as e:
        return {"error": str(e), "one_code_many": [], "one_dev_many": [],
                "total": 0}


def _add_event(ev: str, code: str, **kw):
    rec = {"event": ev, "code": code,
           "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    rec.update(kw)
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with open(LEDGER, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _token() -> str:
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


# ============================================================
# 请求处理
# ============================================================
class Handler(BaseHTTPRequestHandler):
    server_version = "guardian-admin/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (time.strftime("%H:%M:%S"),
                                        fmt % args))

    # ---------- 基础 ----------
    def _send(self, code: int, body: str, ctype="text/html; charset=utf-8",
              cookie: str = ""):
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(raw)

    def _redirect(self, path: str, cookie: str = ""):
        self.send_response(303)
        self.send_header("Location", path)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def _sess_ok(self) -> bool:
        ck = self.headers.get("Cookie", "")
        for part in ck.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "sid":
                exp = SESSION.get(v)
                if exp and exp > time.time():
                    return True
                SESSION.pop(v, None)
        return False

    def _need_login(self, err=""):
        e = f'<div class="err">{html.escape(err)}</div>' if err else ""
        body = f"""<div class="card"><h1>授权管理后台</h1>{e}
<form method="post" action="/login">
<label>管理口令</label>
<input type="password" name="pw" autofocus>
<button>登录</button></form>
<p class="meta" style="margin-top:10px">
口令在服务端 <code>{html.escape(str(TOKEN_FILE))}</code></p></div>"""
        self._send(200, _page("登录", body))

    # ---------- GET ----------
    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        if p == "/health":
            return self._send(200, json.dumps({"ok": True}),
                              "application/json")
        if p == "/login":
            return self._need_login()
        if p == "/logout":
            return self._redirect("/login", "sid=; Path=/; Max-Age=0")
        if not self._sess_ok():
            return self._need_login()

        q = parse_qs(u.query)
        if p == "/":
            return self._page_new(q)
        if p == "/customers":
            return self._page_customers(q)
        if p == "/suspect":
            return self._page_suspect()
        if p == "/manage":
            return self._page_manage(q)
        return self._send(404, _page("404", "<p>页面不存在</p>"))

    # ---------- POST ----------
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        form = {k: v[0] for k, v in parse_qs(raw).items()}
        u = urlparse(self.path)

        if u.path == "/login":
            pw = form.get("pw", "")
            tk = _token()
            if tk and pw and hmac.compare_digest(pw, tk):
                sid = secrets.token_urlsafe(24)
                SESSION[sid] = time.time() + SESSION_TTL
                return self._redirect(
                    "/", f"sid={sid}; Path=/; HttpOnly; SameSite=Lax; "
                         f"Max-Age={SESSION_TTL}")
            return self._need_login("口令错误")

        if not self._sess_ok():
            return self._need_login()

        if u.path == "/gen":
            return self._do_gen(form)
        if u.path == "/edit":
            return self._do_edit(form)
        if u.path == "/void":
            return self._do_status(form, "voided")
        if u.path == "/restore":
            return self._do_status(form, "restored")
        return self._send(404, "not found")

    # ---------- 页面：发码 ----------
    def _page_new(self, q):
        cfg = _CFG
        code_show = (q.get("code", [""])[0] or "").strip()

        prod_opts = "".join(
            f'<option value="{p.id}">{html.escape(p.name)}'
            + ("" if p.is_tiered else "（不分档）") + "</option>"
            for p in cfg.products)

        tier_opts = ""
        for pr in cfg.products:
            for t in pr.tiers:
                tier_opts += (f'<option value="{t.value}" data-p="{pr.id}">'
                              f'{html.escape(cfg.label_of(pr.id, t.value))}'
                              f'</option>')

        md = cfg.device_policy.default_max_devices
        md_opts = ""
        for v, label in ((1, "1 台（默认·限单机）"), (2, "2 台"), (3, "3 台"),
                         (5, "5 台"), (10, "10 台"), (None, "不限台数")):
            sel = " selected" if (md == v) else ""
            md_opts += f'<option value="{"" if v is None else v}"{sel}>{label}</option>'

        show = ""
        if code_show:
            show = (f'<div class="ok"><b>已生成：</b><br>'
                    f'<span class="mono" id="cd">{html.escape(code_show)}</span>'
                    f'<br><button onclick="cp()" style="margin-top:10px">'
                    f'📋 复制授权码</button></div>'
                    f'<script>function cp(){{navigator.clipboard.writeText('
                    f'document.getElementById("cd").innerText);'
                    f'this.innerText="已复制";}}</script>')

        body = f"""{show}<div class="card"><h3>发码</h3>
<form method="post" action="/gen">
<label>产品</label>
<select name="product" id="prod" onchange="upd()">{prod_opts}</select>
<label>档位</label>
<select name="tier" id="tier">{tier_opts}</select>
<label>客户昵称</label>
<input name="customer" placeholder="闲鱼昵称 / 微信名">
<label>联系方式</label>
<input name="contact" placeholder="wx:xxx">
<label>渠道</label>
<input name="channel" placeholder="闲鱼">
<label>成交价</label>
<input name="price" placeholder="99">
<label>允许台数</label>
<select name="max_devices">{md_opts}</select>
<p class="meta">默认限 1 台：客户换电脑会激活失败，需要手动放宽。
想卖「家里几台都能用」就选 2~3 台。</p>
<label>绑定串（选填 → 死绑单机）</label>
<input name="device" placeholder="如 163145d5（客户在授权管理里能看到）">
<button>生成授权码</button></form></div>
<script>
function upd(){{
  var p=document.getElementById('prod').value;
  var opts=document.querySelectorAll('#tier option');
  var first=null, n=0;
  opts.forEach(function(o){{
    var ok=(o.dataset.p===p);
    o.style.display=ok?'':'none';
    if(ok){{ n++; if(!first) first=o; }}
  }});
  if(n===0){{ document.getElementById('tier').style.display='none'; }}
  else {{ document.getElementById('tier').style.display=''; }}
}}
upd();
</script>"""
        return self._send(200, _page("发码", body, _nav("/")))

    def _do_gen(self, form):
        cfg = _CFG
        try:
            from guardian.core import code as codemod, crypto
            prod = int(form.get("product") or 0)
            tier = int(form.get("tier") or 0)
            p = cfg.product_of(prod)
            if not p:
                raise ValueError(f"未知产品 {prod}")
            if not p.is_tiered:
                tier = 0
            elif not p.tier_of(tier):
                raise ValueError(f"档位 {tier} 不在 {p.name}")

            md_raw = (form.get("max_devices") or "").strip()
            md = int(md_raw) if md_raw else None
            dev = (form.get("device") or "").strip().replace("-", "").lower()

            bind = None
            if dev:
                n = len(cfg.device_policy.components) * 2
                if len(dev) != n:
                    raise ValueError(f"绑定串应为 {n} 位十六进制")
                bind = bytes.fromhex(dev)[:4]
                md = None      # 绑定码不再限台

            # 载入密钥
            sec = crypto.load_secret(cfg.secret_file)
            if not sec:
                raise ValueError(f"服务端缺少密钥文件：{cfg.secret_file}")

            keyfile = ROOT / "_key.py"
            tmp = False
            if not keyfile.exists():
                crypto.embed_key_module(sec, keyfile)
                tmp = True
                crypto.reset_cache()

            vals = [0] + [t.value for pr in cfg.products for t in pr.tiers]
            codemod.init_tier_table(vals)

            ic = codemod.make_code(cfg.code_prefix, tier,
                                   product=prod if tier or p.is_tiered else 0,
                                   device_bind=bind, max_devices=md)
            if tmp:
                keyfile.unlink(missing_ok=True)
                crypto.reset_cache()

            LEDGER.parent.mkdir(parents=True, exist_ok=True)
            with open(LEDGER, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "code": ic.code, "product": prod, "tier": tier,
                    "tier_label": cfg.label_of(prod, tier), "ver": ic.ver,
                    "max_devices": md, "device": dev,
                    "customer": (form.get("customer") or "").strip(),
                    "contact": (form.get("contact") or "").strip(),
                    "channel": (form.get("channel") or "").strip(),
                    "price": (form.get("price") or "").strip(),
                    "source": "web-admin",
                    "issued": time.strftime("%Y-%m-%d %H:%M:%S"),
                }, ensure_ascii=False) + "\n")

            return self._redirect("/?code=" + ic.code.replace("-", "%2D"))
        except Exception as e:
            body = (f'<div class="card"><div class="err">生成失败：'
                    f'{html.escape(str(e))}</div>'
                    f'<a href="/">返回</a></div>')
            return self._send(200, _page("失败", body, _nav("/")))

    # ---------- 页面：查客户 ----------
    def _page_customers(self, q):
        cfg = _CFG
        kw = (q.get("q", [""])[0] or "").strip()
        rows = _merged()
        if kw:
            k = kw.lower()
            rows = [r for r in rows
                    if k in json.dumps(r, ensure_ascii=False).lower()]

        items = []
        for r in rows[:200]:
            code = r.get("code", "")
            devs = _devices_of(code)
            tags = []
            if r.get("_voided"):
                tags.append('<span class="tag red">已作废</span>')
            if r.get("device"):
                tags.append('<span class="tag green">绑定版</span>')
            md = r.get("max_devices")
            if md:
                tags.append(f'<span class="tag">{md} 台</span>')
            if devs:
                lim = md or 0
                cls = "red" if (lim and len(devs) > lim) else "green"
                tags.append(f'<span class="tag {cls}">已激活 '
                            f'{len(devs)}{("/" + str(lim)) if lim else ""} 台</span>')

            dev_block = ""
            if devs:
                lines = "".join(
                    f'<div class="mono meta">└ {html.escape(d["device_hash"])}　'
                    f'{html.escape(str(d.get("first_seen", ""))[:16])}　'
                    f'v{html.escape(str(d.get("version", "")))}'
                    f'（上报 {d.get("seen_count", 1)} 次）</div>'
                    for d in devs)
                dev_block = (f'<details style="margin-top:6px">'
                             f'<summary class="meta" style="cursor:pointer">'
                             f'查看激活设备（{len(devs)} 台）</summary>'
                             f'{lines}</details>')
            else:
                dev_block = ('<div class="meta" style="margin-top:6px;color:#999">'
                             '尚未激活（客户还没粘码，或激活时网络不通没上报）'
                             '</div>')

            ec = html.escape(code)
            items.append(f"""<div class="item">
<b>{html.escape(r.get('customer') or '（未填昵称）')}</b>
<span class="meta">　{html.escape(r.get('tier_label') or '')}</span><br>
<span class="meta">{html.escape(r.get('contact') or '')}　
{html.escape(r.get('channel') or '')}　¥{html.escape(str(r.get('price') or ''))}　
{r.get('issued', '')}</span><br>
<span class="mono">{ec}</span>
{''.join(tags)}
{dev_block}
<div style="margin-top:8px">
<a href="/manage?code={ec}" style="display:inline-block;padding:6px 14px;
   background:#1e3a5f;color:#fff;border-radius:8px;text-decoration:none;
   font-size:13px">⚙ 管理</a></div></div>""")

        body = f"""<div class="card"><h3>查客户（共 {len(rows)} 条）</h3>
<form method="get" action="/customers">
<input name="q" value="{html.escape(kw)}"
 placeholder="昵称 / 联系方式 / 授权码 / 部分匹配">
<button>搜索</button></form>
<p class="meta" style="margin-top:8px">
「已激活 N 台」来自客户端上报，点开可看设备码与版本。</p></div>
<div class="card">{''.join(items) or '<p class="meta">没有记录</p>'}</div>"""
        return self._send(200, _page("查客户", body, _nav("/customers")))

    # ---------- 页面：转卖追踪 ----------
    def _page_suspect(self):
        s = _summary()
        if s.get("error"):
            body = (f'<div class="card"><div class="warn">⚠ {html.escape(s["error"])}'
                    f'</div><p class="meta">数据来自客户端激活上报'
                    f'（<code>{html.escape(str(LIC_DB))}</code>）。</p></div>')
            return self._send(200, _page("转卖追踪", body, _nav("/suspect")))

        ocm = "".join(
            f'<div class="item"><span class="mono">{html.escape(x["code_hash"])}'
            f'</span><br><span class="tag red">一码 {x["devices"]} 机</span></div>'
            for x in s["one_code_many"]) or '<p class="meta">暂无数据</p>'
        odm = "".join(
            f'<div class="item"><span class="mono">{html.escape(x["device_hash"])}'
            f'</span><br><span class="tag">一机 {x["codes"]} 码</span></div>'
            for x in s["one_dev_many"]) or '<p class="meta">暂无数据</p>'

        body = f"""<div class="card"><h3>总览</h3>
<p class="meta">上报记录 {s.get('total', 0)} 条 ｜
不同码 {s.get('distinct_codes', 0)} 个 ｜
不同设备 {s.get('distinct_devices', 0)} 台</p></div>
<div class="card"><h3>① 一码多机 —— 强转卖信号</h3>{ocm}</div>
<div class="card"><h3>② 一机多码 —— 收集授权码行为</h3>{odm}</div>"""
        return self._send(200, _page("转卖追踪", body, _nav("/suspect")))

    # ---------- 页面：管理单个客户 ----------
    def _page_manage(self, q):
        cfg = _CFG
        code = (q.get("code", [""])[0] or "").strip()
        rows = [r for r in _merged() if r.get("code") == code]
        if not rows:
            body = '<div class="card"><div class="err">找不到这个授权码</div></div>'
            return self._send(200, _page("管理", body, _nav("/customers")))
        r = rows[0]
        devs = _devices_of(code)
        ec = html.escape(code)

        if devs:
            dl = "".join(
                f'<div class="mono meta">└ {html.escape(d["device_hash"])}　'
                f'{html.escape(str(d.get("first_seen", ""))[:16])}　'
                f'v{html.escape(str(d.get("version", "")))}</div>' for d in devs)
            lim = r.get("max_devices") or 0
            warn = (f'<div class="err">⚠ 已激活 {len(devs)} 台，'
                    f'超过允许的 {lim} 台</div>') if (lim and len(devs) > lim) else ""
            dev_card = (f'<div class="card"><h3>实际激活设备（{len(devs)} 台）</h3>'
                        f'{dl}{warn}<p class="meta" style="margin-top:8px">'
                        f'来自客户端上报。同一台电脑重复激活不重复计数。</p></div>')
        else:
            dev_card = ('<div class="card"><h3>实际激活设备</h3>'
                        '<p class="meta">尚未激活</p></div>')

        status_card = (
            '<div class="card"><h3>作废 / 恢复</h3>'
            '<div class="err">🚫 此授权码已在台账标记为作废<br>'
            '<span class="meta">注意：已经激活的软件仍然可以正常使用'
            '（离线软件无法远程失效）</span></div>'
            '<form method="post" action="/restore">'
            f'<input type="hidden" name="code" value="{ec}">'
            '<button style="background:#17703a">♻ 恢复此授权码</button>'
            '</form></div>'
            if r.get("_voided") else
            '<div class="card"><h3>作废 / 恢复</h3>'
            '<div class="ok">✅ 正常（未作废）</div>'
            '<p class="meta">作废只在本台账标记状态，'
            '<b>不会让客户的软件失效</b>（离线软件无法远程失效）。<br>'
            '用于登记"已退款/已弃用"，方便日后查账。</p>'
            '<form method="post" action="/void" '
            'onsubmit="return confirm(\'确认作废？作废只是后台标记，'
            '已激活的软件仍能用。\')">'
            f'<input type="hidden" name="code" value="{ec}">'
            '<button style="background:#b91c1c">🚫 作废此授权码</button>'
            '</form></div>')

        body = f"""<div class="card"><h3>客户 · {html.escape(r.get('customer') or '未填昵称')}</h3>
<div class="ok" style="margin-bottom:12px">
原档位：<b>{html.escape(r.get('tier_label') or '')}</b>　
原价格：¥{html.escape(str(r.get('price') or ''))}　
台数：{('不限' if not r.get('max_devices') else str(r.get('max_devices')) + ' 台')}<br>
<span class="mono" style="font-size:12px">{ec}</span></div>

<form method="post" action="/edit">
<input type="hidden" name="code" value="{ec}">
<label>客户名称（可直接修改）</label>
<input name="customer" value="{html.escape(r.get('customer') or '')}">
<label>联系方式</label>
<input name="contact" value="{html.escape(r.get('contact') or '')}">
<label>渠道</label>
<input name="channel" value="{html.escape(r.get('channel') or '')}">
<label>备注</label>
<input name="note" value="{html.escape(r.get('note') or '')}">
<button>保存客户信息</button></form></div>

{dev_card}
{status_card}
<div class="card"><a href="/customers">← 返回查客户</a></div>"""
        return self._send(200, _page("管理", body, _nav("/customers")))

    # ---------- 动作 ----------
    def _do_edit(self, form):
        code = form.get("code", "")
        _add_event("customer_edit", code,
                   customer=form.get("customer", ""),
                   contact=form.get("contact", ""),
                   channel=form.get("channel", ""),
                   note=form.get("note", ""))
        return self._redirect("/manage?code=" + code.replace("-", "%2D"))

    def _do_status(self, form, ev: str):
        code = form.get("code", "")
        _add_event(ev, code)
        return self._redirect("/manage?code=" + code.replace("-", "%2D"))


# ============================================================
# 启动
# ============================================================
def configure(cfg, ledger=None, db=None, token_file=None):
    """设置运行参数（服务启动时调用一次）。"""
    global _CFG, LEDGER, LIC_DB, TOKEN_FILE
    _CFG = cfg
    if ledger:
        LEDGER = Path(ledger)
    if db:
        LIC_DB = Path(db)
    if token_file:
        TOKEN_FILE = Path(token_file)


def ensure_token(path: Path | None = None) -> str:
    p = Path(path) if path else TOKEN_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        return p.read_text(encoding="utf-8").strip()
    tk = secrets.token_urlsafe(18)
    p.write_text(tk, encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except Exception:
        pass
    print(f"已生成管理口令 → {p}")
    print(f"口令: {tk}")
    return tk


def serve(port=3011, bind="127.0.0.1", cfg=None, ledger=None, db=None,
          token_file=None):
    configure(cfg, ledger, db, token_file)
    ensure_token(TOKEN_FILE)
    if LIC_DB and not LIC_DB.exists():
        try:
            from guardian.server import license_server as LS
            LS.db_init(LIC_DB)
        except Exception:
            pass
    srv = ThreadingHTTPServer((bind, port), Handler)
    sys.stderr.write(f"guardian admin on http://{bind}:{port}\n")
    srv.serve_forever()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=3011)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--config", default="guardian_config")
    ap.add_argument("--ledger", default="./data/licenses.jsonl")
    ap.add_argument("--db", default="./data/license.db")
    ap.add_argument("--token-file", default="./data/.admin_token")
    a = ap.parse_args()
    mod = __import__(a.config, fromlist=["CFG"])
    serve(a.port, a.bind, mod.CFG, a.ledger, a.db, a.token_file)
