"""使用方配置文件模板 —— 拷成 <你的项目>_config.py 后改。"""

from guardian.config import Config, Product, Tier, DevicePolicy, UnlicensedPolicy

CFG = Config(
    # ---- 身份（★ 发出过码后永不改）----
    app_name="我的工具",
    code_prefix="MYAPP",           # 4-8 个大写字母
    secret_file=".myapp_secret",

    # ---- 业务：产品线与档位 ----
    # 一条产品线 = 一个可以单独卖的东西（一个码只解锁一条）
    products=[
        Product(id=1, name="标准版",
                tiers=[
                    Tier(value=500,  name="轻量"),
                    Tier(value=2000, name="专业"),
                ]),
        # 不分档的产品（如附加模块、永久授权）
        Product(id=2, name="附加模块", tiers=[]),
    ],

    # ---- 台数策略 ----
    device_policy=DevicePolicy(
        default_max_devices=1,     # 发码默认值（None=不限）
        offline_grace_days=7,      # None=断网放行 / 0=断网拒绝 / N=宽限N天
        match_threshold=2,         # 4 项取 2
    ),

    # ---- 未授权策略（商业模式决策）----
    unlicensed=UnlicensedPolicy(
        capture_limit=50,          # 0=不限，>0=最多能处理多少
        allow_download=False,
        allow_export=False,
    ),

    # ---- 服务端（留空 = 不启用上报，纯本地授权）----
    report_endpoint="https://license.example.com/api/report",
    report_enabled=True,
)
