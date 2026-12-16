"""使用方配置文件模板 —— 拷成 <你的项目>_config.py 后改。

最快方式：python -m guardian.tools.issue new --dir <项目目录> --name "我的工具" --prefix MYTOOL
（会自动生成配置、独立密钥、guardian 库拷贝和示例）
"""

from guardian.config import (
    Config, Product, Tier, DevicePolicy, RevocationPolicy, UnlicensedPolicy,
)

CFG = Config(
    # ---- 身份（★ 发出过码后永不改）----
    app_name="我的工具",
    code_prefix="MYAPP",           # 4-8 个大写字母，每个项目独立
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
    # 填了 report_endpoint 后，联网作废校验自动生效：
    #   吊销接口自动推导为 https://license.example.com/api/revoked
    report_endpoint="https://license.example.com/api/report",
    report_enabled=True,

    # ---- 联网作废（吊销）策略（可选，默认值即推荐值）----
    revocation=RevocationPolicy(
        endpoint="",               # 留空 = 由 report_endpoint 推导
        interval_seconds=300,      # 后台周期校验 5 分钟
        action_max_age_seconds=60, # 导出/下载前超过 60s 就即时校验
        offline_grace_hours=72,    # 超过 72h 未成功校验 → 禁导出（可试用）
        cache_ttl_seconds=6 * 3600,
        timeout_seconds=3.0,
    ),
)
