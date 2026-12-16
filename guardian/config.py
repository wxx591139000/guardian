"""guardian.config —— 通用授权防护体系的配置定义。

★ 这是整个库的**配置契约**。使用方不需要改核心代码，只写一个配置文件：

    from guardian.config import Config, Product, Tier, DevicePolicy, UnlicensedPolicy

    CFG = Config(
        app_name="我的工具",
        code_prefix="MYAPP",
        secret_file=".myapp_secret",
        products=[
            Product(id=1, name="基础版",
                    tiers=[Tier(100, "轻量"), Tier(500, "标准")]),
            Product(id=2, name="高级版",
                    tiers=[Tier(2000, "旗舰"), Tier(20000, "至尊")]),
        ],
    )

设计原则（从 sphdl 六次迭代里学到的）：
  · 码型版本只增不减 —— 已售客户的码永远有效
  · 台数默认保守（1 台），放宽由作者显式决定
  · 断网策略必须显式配置，不允许"忘了配导致要么全拦要么全放"
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


# ============================================================
# 档位 / 产品线
# ============================================================
@dataclass(frozen=True)
class Tier:
    """一个档位。

    value: 该档位的**唯一数值标识**（写进授权码）。
           ★ 一旦发出过码就**永远不能改**（改了已售客户的码会失效或降级）。
           建议取业务上有意义的数：条数 / 天数 / 座位数 / 功能点数。
    name:  展示名（可随时改，不影响已发出的码）。

    为什么 value 和 name 分开：
      sphdl 曾把「旗舰」从 20000 改到 2000，因为码里存的是数值而不是名字，
      已售客户的码不受影响 —— 这正是这么设计的价值。
    """
    value: int
    name: str
    note: str = ""

    @property
    def label(self) -> str:
        """展示用全名（名称 + 数值），如「标准（500 条）」。

        ★ 数值后缀要不要带、怎么带，由使用方的 label_fmt 决定。
        """
        return f"{self.name}（{self.value}）"


@dataclass(frozen=True)
class Product:
    """一条产品线。★ 一个授权码只能解锁一条产品线（互斥）。

    id:   产品号（1-255，写进码）。★ 发出过就永不改。
    name: 展示名。
    tiers: 该产品的档位列表。空列表 = 该产品不分档（如"附加模块"）。
    """
    id: int
    name: str
    tiers: list[Tier] = field(default_factory=list)

    def tier_of(self, value: int) -> Optional[Tier]:
        for t in self.tiers:
            if t.value == int(value):
                return t
        return None

    @property
    def is_tiered(self) -> bool:
        return bool(self.tiers)


# ============================================================
# 策略
# ============================================================
@dataclass
class DevicePolicy:
    """台数与设备绑定策略。

    default_max_devices:
        发码时台数下拉的**默认值**。★ 保守起见默认 1。
        设为 None 表示默认"不限台数"。
    offline_grace_days:
        断网宽限天数，决定断网时能不能激活：
          None → 断网一律放行（最宽松，JetBrains 风格）
          0    → 断网拒绝激活（最严）
          N>0  → 断网可用 N 天，之后必须联网验证一次（推荐折中）
    match_threshold:
        设备指纹容错：N 个分量中匹配几个即通过。
        4 项取 2 = 换硬盘/换主板/重装系统都不失效，换整机才失效。
        设为 len(components) 表示严格全匹配（不推荐，误伤率高）。
    components:
        参与指纹的分量名（见 core/device.py 支持的来源）。
        顺序会写进绑定串，**发出过绑定码后不要改顺序**。
    """
    default_max_devices: Optional[int] = 1
    offline_grace_days: Optional[int] = 7
    match_threshold: int = 2
    components: tuple[str, ...] = ("machine_guid", "board_uuid",
                                   "cpu_id", "disk_serial")


@dataclass
class RevocationPolicy:
    """联网作废（吊销）校验策略。

    ★ 仅当 `Config.report_endpoint` 非空（或显式设置 endpoint）时生效。
      纯离线项目不用配它，行为与 v1.0.0 完全一致。

    设计来自 sphdl 2026-12-13 作废机制审计（D1–D4）：
      · 校验时机不能只靠定时器：激活时 + 导出/下载前 + 周期，三处都要
      · 命中后必须真的降档（Guard.info() 对被作废产品线返回 None）
      · 按产品线隔离：只封被作废码对应的那条，不连坐其它产品线
      · 离线不能永久放行：超时未成功校验 → 禁止导出（试用不受影响）
    """
    endpoint: str = ""
    """吊销名单接口。留空 = 由 report_endpoint 自动推导
    （https://host/api/report → https://host/api/revoked）。"""

    interval_seconds: int = 300
    """后台周期校验间隔（秒），默认 300（5 分钟）。"""

    action_max_age_seconds: int | None = 60
    """导出/下载前允许复用多旧的校验结果（秒），默认 60。
    超过就当场同步校验一次（超时 timeout_seconds）。0 = 每次动作都校验；
    None = 动作前不校验（只靠后台周期）。"""

    offline_grace_hours: int | None = 72
    """超过多少小时没有**成功**校验过 → 离线过期：允许试用，禁止导出/下载。
    None = 不启用（旧行为：一直放行）。"""

    cache_ttl_seconds: int = 6 * 3600
    """断网时最后一份成功名单的可用时长（秒），默认 6 小时。"""

    timeout_seconds: float = 3.0
    """同步校验超时（秒）。导出前校验用短超时，避免界面长时间卡住。"""

    auto_start: bool = True
    """Guard 构造时是否自动启动后台周期校验线程。测试/CLI 可设 False。"""


@dataclass
class UnlicensedPolicy:
    """未授权时允许做什么。

    ★ 这是**商业模式决策**，不是技术决策。三种典型：
      · 全部禁止（capture_limit=0）—— 最严，客户看不到效果
      · 可试用不可导出（capture_limit=N, allow_download=False）—— 推荐
      · 完全放开只限制高级功能（capture_limit=0 表示不限）

    为什么推荐"可试用不可导出"：
      客户能完整看到工具确实有用（列表一直在涨），但拿不到成品文件。
      成交率明显高于"什么都看不到"。
    """
    capture_limit: int = 0            # 0 = 不限；>0 = 最多能处理多少个
    allow_download: bool = False
    allow_export: bool = False
    message: str = ("未授权：可以预览和试用，但不能导出成品。\n"
                    "请向发布方获取授权码后激活。")


@dataclass
class Config:
    """全局配置。使用方只需要构造一次。"""

    # ---- 身份（★ 发出过码后永不改）----
    app_name: str = "MyApp"
    code_prefix: str = "MYAPP"        # 4-8 个大写字母，用于视觉区分
    secret_file: str = ".myapp_secret"

    # ---- 业务定义 ----
    products: list[Product] = field(default_factory=list)
    device_policy: DevicePolicy = field(default_factory=DevicePolicy)
    unlicensed: UnlicensedPolicy = field(default_factory=UnlicensedPolicy)

    # ---- 服务端 ----
    report_endpoint: str = ""         # 空 = 不启用上报
    report_enabled: bool = True
    admin_port: int = 3011
    revocation: RevocationPolicy = field(default_factory=RevocationPolicy)

    # ---- 存储位置（默认跟程序放一起，便携布局）----
    home_dir: Optional[Path] = None   # None = 自动判定（exe 目录 / 源码目录）

    # ---- 展示 ----
    tier_label_fmt: str = "{name}（{value}）"
    """档位展示格式。可用 {name} {value}。
    sphdl 用的是「标准（1000 条）」，即 value 后自带单位 —— 那需要自己传 name。
    """

    def __post_init__(self):
        if not self.code_prefix.isalpha() or not self.code_prefix.isupper():
            raise ValueError("code_prefix 必须是全大写字母（如 MYAPP）")
        if not (3 <= len(self.code_prefix) <= 8):
            raise ValueError("code_prefix 长度需 3-8")
        if not self.products:
            raise ValueError("至少要定义一个 product")
        ids = [p.id for p in self.products]
        if len(ids) != len(set(ids)):
            raise ValueError("product id 不能重复")
        for p in self.products:
            vals = [t.value for t in p.tiers]
            if len(vals) != len(set(vals)):
                raise ValueError(f"产品 {p.name} 的档位 value 不能重复")

    # ---------- 便捷查询 ----------
    def product_of(self, pid: int) -> Optional[Product]:
        for p in self.products:
            if p.id == int(pid):
                return p
        return None

    def all_tiers(self) -> list[tuple[Product, Tier]]:
        out = []
        for p in self.products:
            for t in p.tiers:
                out.append((p, t))
        return out

    def label_of(self, product_id: int, tier_value: int) -> str:
        p = self.product_of(product_id)
        if not p:
            return f"未知产品({product_id})"
        if not p.is_tiered:
            return p.name                    # 不分档产品 → 直接显示产品名
        t = p.tier_of(tier_value)
        if not t:
            return f"{p.name}·未知档位({tier_value})"
        return self.tier_label_fmt.format(name=t.name, value=t.value,
                                          product=p.name)

    def home(self) -> Path:
        """应用主目录（配置/日志/数据都放这里）。"""
        if self.home_dir:
            return Path(self.home_dir)
        import sys
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
        return Path(__file__).resolve().parent.parent

    def revocation_enabled(self) -> bool:
        """联网作废校验是否启用：有服务端（上报或吊销地址）且未被关闭。"""
        if not self.report_enabled:
            return False
        return bool(self.report_endpoint or self.revocation.endpoint)
