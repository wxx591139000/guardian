from guardian.config import Config, Product, Tier, DevicePolicy, UnlicensedPolicy

CFG = Config(
    app_name="DemoApp",
    code_prefix="DEMO",
    secret_file=".demo_secret",
    products=[
        Product(id=1, name="基础版", tiers=[Tier(100, "轻量"), Tier(500, "标准")]),
        Product(id=2, name="高级版", tiers=[Tier(2000, "旗舰"), Tier(20000, "至尊")]),
        Product(id=3, name="附加模块", tiers=[]),
    ],
    device_policy=DevicePolicy(default_max_devices=1, offline_grace_days=7),
    unlicensed=UnlicensedPolicy(capture_limit=50, allow_download=False),
)
