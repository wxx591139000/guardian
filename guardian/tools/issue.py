"""guardian.tools.issue —— 作者侧发码 CLI + 台账。

用法（作者机器上）：

    # ① 首次：生成密钥（只做一次，务必备份）
    python -m guardian.tools.issue init-key --secret .myapp_secret

    # ② 导出构建密钥（打包前注入）
    python -m guardian.tools.issue export-key --secret .myapp_secret \
        --out ./_key.py

    # ③ 发码
    python -m guardian.tools.issue gen --product 1 --tier 500 \
        --customer "闲鱼昵称" --channel 闲鱼 --price 99 --max-devices 1

    # ④ 查台账
    python -m guardian.tools.issue ledger --find "昵称"

    # ⑤ 核验某个码
    python -m guardian.tools.issue verify <码>

台账是 **append-only 事件流**（永不 UPDATE 旧行）：
    正常发码    → 一行完整记录
    改客户名    → 追加 {"event":"customer_edit", ...}
    作废/恢复   → 追加 {"event":"voided"/"restored", ...}
    改档位      → 新码一行 + 旧码追加 {"event":"superseded", ...}

为什么 append-only：
    ① 审计完整（谁在什么时候改了什么）
    ② 不会因为并发写冲突丢数据
    ③ 改错了还能从历史恢复
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

# 允许直接 `python -m guardian.tools.issue` 运行
ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _ledger_path() -> Path:
    return Path(os.environ.get("GUARDIAN_LEDGER", "./data/licenses.jsonl"))


def ledger_all(path: Path | None = None) -> list:
    p = Path(path) if path else _ledger_path()
    if not p.exists():
        return []
    out = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            out.append(json.loads(ln))
        except Exception:
            continue
    return out


def ledger_add(rec: dict, path: Path | None = None) -> Path:
    p = Path(path) if path else _ledger_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    rec.setdefault("issued", time.strftime("%Y-%m-%d %H:%M:%S"))
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return p


def merged_rows(path: Path | None = None) -> list:
    """把事件流合并成"当前状态"的客户列表。

    ★ 三个函数缺一不可（sphdl 踩过：漏一个界面就错）：
        merged_rows()  —— 事件必须被排除，否则 8 条事件变成 8 个"客户"
        status_of()    —— 取该码**最后一条**状态事件（作废可反复切换）
        find_row()     —— 找原始记录并合并最新 customer_edit
                          （不合并 → 改名后升级会退回旧名）
    """
    rows = ledger_all(path)
    by_code = {}
    edits = {}
    status = {}
    for r in rows:
        ev = r.get("event")
        if ev == "customer_edit":
            edits[r.get("code", "")] = r
        elif ev in ("voided", "restored"):
            status[r.get("code", "")] = ev
        elif ev == "superseded":
            status[r.get("code", "")] = "superseded"
        elif r.get("code"):
            by_code[r["code"]] = dict(r)

    out = []
    for code, base in by_code.items():
        e = edits.get(code)
        if e:
            for k in ("customer", "contact", "channel", "note"):
                if e.get(k) is not None:
                    base[k] = e[k]
        st = status.get(code)
        base["_voided"] = (st == "voided")
        base["_superseded"] = (st == "superseded")
        base["_status"] = st or "active"
        out.append(base)
    out.sort(key=lambda r: r.get("issued", ""), reverse=True)
    return out


def status_of(code: str, path: Path | None = None) -> str:
    """active / voided / restored / superseded（取最后一条状态事件）。"""
    st = "active"
    for r in ledger_all(path):
        if r.get("event") in ("voided", "restored", "superseded") \
                and r.get("code") == code:
            st = r["event"]
    return st


def find_row(code: str, path: Path | None = None) -> dict | None:
    for r in merged_rows(path):
        if r.get("code") == code:
            return r
    return None


# ============================================================
# CLI
# ============================================================
def _load_cfg(explicit: str = ""):
    """加载使用方的配置。

    查找顺序（★ 2026-10-20 修正：接入说明让 AI 写 `<项目>_config.py`，
    但 CLI 只找 `guardian_config.py` → 报"找不到配置文件"。现在两者都支持）：

      ① 显式指定（--config）
      ② guardian_config
      ③ guardic_conf / guard_conf
      ④ 自动扫描当前目录下的 `*_config.py`（取第一个含 CFG 的）

    这样 AI 按接入说明写的 `<项目>_config.py` 能直接被找到。
    """
    import glob
    import importlib
    import os

    candidates = []
    if explicit:
        candidates.append(explicit)
    candidates += ["guardian_config", "guardian_conf", "guard_conf"]

    # ④ 自动扫描 *_config.py
    try:
        for f in sorted(glob.glob("*_config.py")):
            mod = f[:-3]
            if mod in candidates:
                continue
            candidates.append(mod)
    except Exception:
        pass

    tried = []
    for name in candidates:
        try:
            mod = importlib.import_module(name)
            cfg = getattr(mod, "CFG", None)
            if cfg is not None:
                return cfg
        except Exception as e:
            tried.append(f"{name}({type(e).__name__})")
            continue

    print("❌ 找不到配置文件", file=sys.stderr)
    print(f"   已尝试: {', '.join(tried) or ', '.join(candidates)}", file=sys.stderr)
    print("   请确认当前目录下有 <项目>_config.py 且里面有 CFG 变量，", file=sys.stderr)
    print("   或用 --config <模块名> 显式指定", file=sys.stderr)
    sys.exit(2)


def cmd_init_key(args):
    from guardian.core import crypto
    p = Path(args.secret)
    if p.exists() and not args.force:
        sec = crypto.load_secret(p)
        print(f"⚠ 密钥已存在，未覆盖：{p}")
        print(f"  指纹: {crypto.secret_fingerprint(sec or b'')}")
        print("  要强制重建请加 --force（⚠️ 会让所有已售码失效）")
        return 0
    sec = crypto.generate_secret(p, force=args.force)
    print(f"✅ 已生成密钥: {p}")
    print(f"   指纹: {crypto.secret_fingerprint(sec)}")
    print()
    print("⚠️ 立即备份这个文件！丢失后所有已发出的码都无法再生成/更换。")
    print("   建议存到：U 盘 + 网盘 + 密码管理器（三处）")
    return 0


def cmd_export_key(args):
    from guardian.core import crypto
    sec = crypto.load_secret(args.secret)
    if not sec:
        print(f"❌ 读不到密钥: {args.secret}", file=sys.stderr)
        return 2
    out = Path(args.out)
    crypto.embed_key_module(sec, out)
    print(f"✅ 已导出构建密钥: {out}")
    print(f"   指纹: {crypto.secret_fingerprint(sec)}")
    print()
    print("⚠️ 这个文件：")
    print("   · 必须写进 .gitignore（绝不入库）")
    print("   · PyInstaller 会把它编译进 exe（用户看不到源码）")
    print("   · 打包完可以删除")
    return 0


def cmd_gen(args):
    from guardian.core import code as codemod, crypto
    cfg = _load_cfg(getattr(args, "config", "") or "")

    # ★ 未指定 --secret 时用配置里的 secret_file
    sec_path = args.secret or cfg.secret_file
    sec = crypto.load_secret(sec_path)
    if not sec:
        print(f"❌ 读不到密钥: {sec_path}", file=sys.stderr)
        print("   发码需要密钥（作者侧）", file=sys.stderr)
        print("   首次使用：python -m guardian.tools.issue init-key "
              f"--secret {cfg.secret_file}", file=sys.stderr)
        return 2

    # 临时注入
    import importlib
    keyfile = ROOT / "_key.py"
    tmp_created = False
    if not keyfile.exists():
        crypto.embed_key_module(sec, keyfile)
        tmp_created = True
    crypto.reset_cache()
    importlib.reload(codemod)
    importlib.reload(crypto)

    vals = [0]
    for p in cfg.products:
        for t in p.tiers:
            vals.append(t.value)
    codemod.init_tier_table(vals)

    prod = cfg.product_of(args.product)
    if not prod:
        print(f"❌ 未知产品 {args.product}，可选: "
              f"{[p.id for p in cfg.products]}", file=sys.stderr)
        return 2

    tier = args.tier
    if prod.is_tiered:
        if not prod.tier_of(tier):
            print(f"❌ 档位 {tier} 不在 {prod.name} 里，可选: "
                  f"{[t.value for t in prod.tiers]}", file=sys.stderr)
            return 2
    else:
        tier = 0

    bind = None
    if args.device:
        d = args.device.strip().replace("-", "").lower()
        if len(d) != len(cfg.device_policy.components) * 2:
            print(f"❌ 绑定串位数不对：{len(d)}，应为 "
                  f"{len(cfg.device_policy.components)*2}（如 163145d5）",
                  file=sys.stderr)
            return 2
        bind = bytes.fromhex(d)[:4]

    ic = codemod.make_code(
        cfg.code_prefix, tier, product=args.product,
        device_bind=bind,
        max_devices=(args.max_devices if not bind else None),
    )

    label = cfg.label_of(args.product, tier)
    print("=" * 70)
    print(f"  {ic.code}")
    print("=" * 70)
    print(f"  产品: {prod.name}")
    print(f"  档位: {label}")
    print(f"  码型: v{ic.ver}"
          + ("（死绑单机）" if ic.device_bound else
             (f"（限 {args.max_devices} 台）" if args.max_devices else "")))
    print()

    ledger_add({
        "code": ic.code, "product": args.product, "tier": tier,
        "tier_label": label, "ver": ic.ver,
        "max_devices": args.max_devices if not bind else None,
        "device": args.device or "",
        "customer": args.customer or "", "contact": args.contact or "",
        "channel": args.channel or "", "price": str(args.price or ""),
        "note": args.note or "",
        "source": "cli",
    })
    print(f"  已记账")

    if tmp_created:
        keyfile.unlink(missing_ok=True)
        crypto.reset_cache()
    return 0


def cmd_verify(args):
    from guardian.core import code as codemod, crypto
    cfg = _load_cfg(getattr(args, "config", "") or "")
    sec = crypto.load_secret(args.secret) if args.secret else None

    keyfile = ROOT / "_key.py"
    tmp = False
    if sec and not keyfile.exists():
        crypto.embed_key_module(sec, keyfile)
        tmp = True
    crypto.reset_cache()

    vals = [0] + [t.value for p in cfg.products for t in p.tiers]
    codemod.init_tier_table(vals)

    info = codemod.verify_code(cfg.code_prefix, args.code)
    if not info:
        print("❌ 无效授权码")
        if not sec:
            print("   （未提供 --secret，且无构建密钥 → 一律无效，这是设计如此）")
    else:
        print(f"✅ 有效")
        print(f"   {codemod.describe(info, cfg.label_of)}")
        print(f"   码型 v{info.ver} / 档位值 {info.tier} / 产品 {info.product}")
    if tmp:
        keyfile.unlink(missing_ok=True)
        crypto.reset_cache()
    return 0 if info else 1


def cmd_ledger(args):
    rows = merged_rows()
    if args.find:
        k = args.find.lower()
        rows = [r for r in rows
                if k in json.dumps(r, ensure_ascii=False).lower()]
    if not rows:
        print("没有记录")
        return 0
    print(f"{'客户':<16} {'档位':<18} {'价格':>6}  {'台数':<6} {'状态':<8} 码")
    print("-" * 100)
    for r in rows:
        md = r.get("max_devices")
        print(f"{(r.get('customer') or '(空)'):<16} "
              f"{(r.get('tier_label') or ''):<18} "
              f"{('¥' + str(r.get('price', ''))):>6}  "
              f"{('不限' if not md else str(md) + ' 台'):<6} "
              f"{r.get('_status', 'active'):<8} {r.get('code', '')[:32]}")
    print(f"\n共 {len(rows)} 条")
    return 0


def cmd_new(args):
    from guardian.tools import scaffold
    return scaffold.create_project(args.dir, args.name, args.prefix,
                                   args.slug, args.force)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="guardian.tools.issue",
                                 description="授权码发码工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("new", help="为新项目生成接入骨架（配置+密钥+示例）")
    p.add_argument("--dir", required=True)
    p.add_argument("--name", default="MyApp")
    p.add_argument("--prefix", required=True)
    p.add_argument("--slug", default="")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_new)

    p = sub.add_parser("init-key", help="生成密钥（只做一次）")
    p.add_argument("--secret", default=".myapp_secret")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_init_key)

    p = sub.add_parser("export-key", help="导出构建期密钥 _key.py")
    p.add_argument("--secret", default=".myapp_secret")
    p.add_argument("--out", default="./_key.py")
    p.set_defaults(fn=cmd_export_key)

    p = sub.add_parser("gen", help="生成授权码")
    p.add_argument("--product", type=int, required=True)
    p.add_argument("--tier", type=int, default=0)
    p.add_argument("--customer", default="")
    p.add_argument("--contact", default="")
    p.add_argument("--channel", default="")
    p.add_argument("--price", default="")
    p.add_argument("--note", default="")
    p.add_argument("--device", default="", help="绑定串（8 位 hex）→ 死绑单机")
    p.add_argument("--max-devices", type=int, default=None, help="限 N 台")
    # ★ 默认从配置文件读 secret_file，避免"配了 A 名却要传 B 名"
    p.add_argument("--secret", default=None)
    p.add_argument("--config", default="", help="配置模块名（默认自动查找 *_config.py）")
    p.set_defaults(fn=cmd_gen)

    p = sub.add_parser("verify", help="核验授权码")
    p.add_argument("code")
    p.add_argument("--secret", default="")
    p.add_argument("--config", default="", help="配置模块名")
    p.set_defaults(fn=cmd_verify)

    p = sub.add_parser("ledger", help="查台账")
    p.add_argument("--find", default="")
    p.set_defaults(fn=cmd_ledger)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
