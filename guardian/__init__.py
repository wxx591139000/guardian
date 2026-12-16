"""guardian —— 通用授权防护体系。

给任何离线桌面工具套用的授权 + 防盗组件。纯标准库，零第三方依赖。

快速接入：
    from guardian.config import Config, Product, Tier
    from guardian.client import Guard

    CFG = Config(app_name="我的工具", code_prefix="MYAPP",
                 products=[Product(1, "基础版", [Tier(500, "标准")])])
    g = Guard(CFG)
    ok, msg = g.activate("MYAPP-XXXX-...")
"""
__version__ = "1.1.0"

from .config import Config, Product, Tier, DevicePolicy, RevocationPolicy, UnlicensedPolicy

__all__ = ["Config", "Product", "Tier", "DevicePolicy", "RevocationPolicy",
           "UnlicensedPolicy", "__version__"]
