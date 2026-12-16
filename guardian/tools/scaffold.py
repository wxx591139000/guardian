"""guardian.tools.scaffold —— 一键为新项目生成接入骨架。

目标：让别的产品「拿过去改改配置就能用」。

用法：
    python -m guardian.tools.issue new --dir ../我的工具 --name "我的工具" --prefix MYTOOL
    # 或
    python -m guardian.tools.scaffold --dir ../我的工具 --name "我的工具" --prefix MYTOOL

生成：
    <dir>/<slug>_config.py     ★ 唯一需要改的文件（产品/档位/策略/服务端地址）
    <dir>/.<slug>_secret       独立密钥（每个项目必须独立；勿入库）
    <dir>/guardian/            guardian 库拷贝（可直接运行，无需 pip 安装）
    <dir>/example_guard.py     最小接入示例
    <dir>/.gitignore           忽略密钥/本地数据
"""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _slugify(text: str) -> str:
    s = re.sub(r"[^0-9a-zA-Z_]+", "_", text or "").strip("_").lower()
    if not s:
        s = "myapp"
    if s[0].isdigit():
        s = "app_" + s
    return s


_CONFIG_TMPL = '''"""<{name}> 的 guardian 配置 —— 这是唯一需要改的文件。

改完之后：
  1) 发测试码：python -m guardian.tools.issue gen --product 1 --tier 500 --customer 测试
  2) 跑示例：  python example_guard.py
  3) 发正式码：python -m guardian.tools.issue gen --product 1 --tier 500 --customer "客户名" --max-devices 1

★ 发出第一个码之后不要再改 code_prefix / 档位 value / 产品 id —— 已售码会失效或降级。
  档位名 name 可以随时改；新增档位只能往列表末尾追加。
"""
from guardian.config import (
    Config, Product, Tier, DevicePolicy, RevocationPolicy, UnlicensedPolicy,
)

CFG = Config(
    # ---------- 身份（★ 发出过码后永不改）----------
    app_name={app_name!r},
    code_prefix={prefix!r},          # 4-8 位大写字母，必须与其他项目不同
    secret_file={secret!r},

    # ---------- 业务：产品线与档位（按需改）----------
    products=[
        Product(id=1, name="标准版",
                tiers=[Tier(value=100, name="基础"),
                       Tier(value=500, name="专业")]),
        # 需要多档位/多产品就照上面继续加，例如：
        # Product(id=2, name="高级版", tiers=[Tier(value=2000, name="旗舰")]),
    ],

    # ---------- 策略 ----------
    device_policy=DevicePolicy(
        default_max_devices=1,       # 发码默认台数（None=不限）
        offline_grace_days=7,        # 断网宽限天数（None=一直放行 / 0=断网拒绝）
    ),
    unlicensed=UnlicensedPolicy(
        capture_limit=50,            # 未授权能试用多少（0=不限）
        allow_download=False,        # 未授权不能导出成品
        allow_export=False,
    ),

    # ---------- 服务端（没有服务端就留空）----------
    report_endpoint="",              # 例：https://license.example.com/api/report
    # 填了 report_endpoint 后，联网作废校验自动生效：
    #   吊销接口自动推导为 https://license.example.com/api/revoked
    #   导出/下载前即时校验 + 后台每 5 分钟校验
    revocation=RevocationPolicy(
        # endpoint="",               # 一般不用填；接口路径不同时再手工指定
        interval_seconds=300,
        action_max_age_seconds=60,
        offline_grace_hours=72,
    ),
)
'''

_EXAMPLE = '''"""最小接入示例：看门禁、激活、导出。

运行：python example_guard.py
"""
from guardian.client import Guard

try:
    from {slug}_config import CFG
except ImportError:
    from guardian_config import CFG


def main():
    g = Guard(CFG, log_fn=lambda lv, msg: print(f"[{{lv}}] {{msg}}"))
    if g.startup_warning:
        print("⚠ 启动提示：", g.startup_warning)

    pid = CFG.products[0].id
    print("当前授权：", g.label(pid))

    # 1) 受保护动作前的门禁
    ok, msg = g.check_action(pid, "export")
    if not ok:
        print("门禁拒绝：", msg)
        # 2) 让客户看设备码（用于发绑定码）
        di = g.device_info(wait=5)
        if di["ready"]:
            print("本机设备码：", di["display"])
            print("绑定串：    ", di["token"])
        # 3) 激活
        code = input("粘贴授权码（直接回车跳过）: ").strip()
        if code:
            print("激活结果：", g.activate(code))
        ok2, msg2 = g.check_action(pid, "export")
        print("再次检查：", ok2, msg2)
    else:
        print("✅ 允许导出")

    # 进程活着时后台线程会每 5 分钟校验一次；退出前可显式停掉
    g.stop_revoke_watch()


if __name__ == "__main__":
    main()
'''

_GITIGNORE = """# ★★ 密钥红线：绝不入库
*.secret
.guardian_secret
_key.py
.admin_token
.env

# 客户端本地数据（授权状态）
config.json
config.json.bak
.devcache.json
.revocation_cache.json

# 服务端数据
data/
*.jsonl
*.db

__pycache__/
*.pyc
.venv/
dist/
build/
"""


def create_project(target, app_name: str, code_prefix: str,
                   slug: str = "", force: bool = False) -> int:
    from guardian.core import crypto

    target = Path(target).resolve()
    slug = _slugify(slug or target.name)
    prefix = (code_prefix or "").strip().upper()
    if not prefix.isalpha() or not (3 <= len(prefix) <= 8):
        print("❌ --prefix 需为 3-8 位大写字母（如 MYTOOL）", file=sys.stderr)
        return 2
    if prefix == "SPHDL":
        print("❌ 不能复用 SPHDL（已被视频号下载器占用）", file=sys.stderr)
        return 2

    if target.exists() and any(target.iterdir()) and not force:
        print(f"❌ 目录非空：{target}\n   如确实要写入请加 --force", file=sys.stderr)
        return 2
    target.mkdir(parents=True, exist_ok=True)

    secret_file = f".{slug}_secret"
    secret_path = target / secret_file

    # ① 配置文件
    cfg_path = target / f"{slug}_config.py"
    if cfg_path.exists() and not force:
        print(f"⚠ 已存在，未覆盖：{cfg_path.name}")
    else:
        cfg_path.write_text(
            _CONFIG_TMPL.format(name=app_name, app_name=app_name, prefix=prefix,
                                secret=secret_file),
            encoding="utf-8")

    # ② 独立密钥（不覆盖已有）
    if secret_path.exists():
        sec = crypto.load_secret(secret_path)
        print(f"⚠ 密钥已存在，未覆盖：{secret_file}")
    else:
        sec = crypto.generate_secret(secret_path)
        print(f"✅ 已生成独立密钥：{secret_file}（指纹 {crypto.secret_fingerprint(sec)}）")
    if sec:
        print(f"   密钥指纹: {crypto.secret_fingerprint(sec)}")

    # ③ 拷贝 guardian 库（自包含，无需 pip 安装）
    dst_pkg = target / "guardian"
    src_pkg = ROOT / "guardian"
    if dst_pkg.exists():
        print("⚠ guardian/ 已存在，跳过拷贝")
    else:
        shutil.copytree(
            src_pkg, dst_pkg,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
        print("✅ 已拷贝 guardian/ 库到项目内")

    # ④ 示例与 .gitignore
    ex_path = target / "example_guard.py"
    if not ex_path.exists() or force:
        ex_path.write_text(_EXAMPLE.format(slug=slug), encoding="utf-8")
    gi_path = target / ".gitignore"
    if not gi_path.exists() or force:
        gi_path.write_text(_GITIGNORE, encoding="utf-8")

    print()
    print("=" * 60)
    print("  项目骨架已生成：", target)
    print("=" * 60)
    print(f"  1) 改配置：{cfg_path.name}（产品/档位/台数/服务端地址）")
    print("  2) 发测试码（在该目录下执行）：")
    print(f"     python -m guardian.tools.issue gen --product 1 --tier 100 --customer 测试")
    print("  3) 跑示例：python example_guard.py")
    print("  4) 接入自己的界面：from guardian.client import Guard")
    print("  5) 部署服务端（可选）：见 guardian 的 docs/DEPLOY.md")
    print()
    print("  ⚠ 备份密钥文件到 U 盘 + 网盘 + 密码管理器；丢失后已发码无法重发。")
    return 0


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="guardian 新项目骨架生成器")
    ap.add_argument("--dir", required=True, help="目标项目目录")
    ap.add_argument("--name", default="MyApp", help="应用显示名")
    ap.add_argument("--prefix", required=True, help="授权码前缀（3-8 位大写字母）")
    ap.add_argument("--slug", default="", help="配置模块前缀（默认取目录名）")
    ap.add_argument("--force", action="store_true", help="覆盖配置/示例（不碰密钥）")
    a = ap.parse_args(argv)
    return create_project(a.dir, a.name, a.prefix, a.slug, a.force)


if __name__ == "__main__":
    sys.exit(main())
