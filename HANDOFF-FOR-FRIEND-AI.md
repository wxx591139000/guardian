# guardian 授权体系 · 交接文档（给朋友的 AI）

> **读者**：接手把 guardian 接进新产品的 AI 助手。你的朋友（人类）把这份文档 + guardian 仓库交给你。
> **仓库**：<https://github.com/wxx591139000/guardian> ｜ **版本**：v1.1.0（2026-12-16，commit `890f812`）
> **依赖**：纯 Python 标准库，**零第三方依赖**，Python ≥ 3.10；客户端支持 Windows / Linux / macOS
> **自包含**：读完这一份就能完成接入、发第一枚码、部署服务端并自证正确；需要你朋友拍板的地方已单独标出。

---

## 0. 给朋友（人类）的一页纸

- guardian 是一套**离线软件卖钱用的授权组件**：授权码（HMAC 防伪造）+ 设备绑定 + 限台数 + 联网作废 + 追溯 + 手机发码后台。它**不含任何业务逻辑**，你的产品卖什么档、给不给试用，全部写在你自己的配置文件里。
- 你只需要：**改一份 `<项目>_config.py`**，不碰库代码。
- 三种能力档位，按需要选：
  1. **纯本地授权**：不需要服务器，发码用命令行。有码/绑定/限台校验，但**作废只是台账标记**（拦不住人）。
  2. **带服务端**：多出「限 N 台真实统计」「联网作废真拦截」「手机发码后台」「激活设备追溯」。
- 你的 AI 拿到这份文档 + 仓库（或 `dist/guardian-v1.1.0.zip`）后，**先回答第 1 节的 6 个问题**，再按第 3 节开工。
- 一件绝对不能忘的事：**`.xxx_secret` 密钥文件离线备份**（U 盘 + 网盘）。丢了以后所有已发出的码都无法再生成或换发。

---

## 1. 你（AI）开工前先问清这 6 件事

一次问完，不要逐项反复追问。答案会直接写成配置；**第 1、2 项在你发出第一枚授权码之后永不能改**。

| # | 问题 | 为什么必须朋友定 |
|---|---|---|
| 1 | 产品怎么划分售卖单元？（哪些是「产品线」，哪些是「同一产品下的档位」） | 一条产品线 = 一个单独卖的单元，一个授权码只解锁一条 |
| 2 | 每条产品线的档位用什么**数字**表示、叫什么名字？（数字会写进码里） | 发出过码后 `value` 不能改，改了老客户的码会失效或降级 |
| 3 | 客户买几个设备？默认限 1 台，还是按台数卖？ | 体验 vs 转卖风险 |
| 4 | 未授权时允许客户做什么？（完全不能用 / 可试用不可导出 / 只锁高级功能） | 商业模式决策 |
| 5 | 有没有 VPS（或愿不愿意租一台）？要不要手机发码后台、作废真拦截？ | 决定走「路线 A 纯本地」还是「路线 B 带服务端」 |
| 6 | `code_prefix` 想用什么？（3–8 位大写字母，全局唯一，建议项目缩写，**不要用 `SPHDL`**） | 发出过码后永不能改 |

> 朋友答不上来的项，按本文件推荐值给默认（见 §4），并明确告诉他「这是默认，发码前可改，发码后不可改」。

---

## 2. 30 秒了解它

### 能力清单

| 能力 | 说明 |
|---|---|
| 授权码 | HMAC-SHA256 签名，4 种码型并存（v1–v4，旧码永不失效），码里带产品线 / 档位 / 有效期 / 可选死绑 |
| 设备绑定 | 4 项指纹（主板 GUID / 主板 UUID / CPU / 硬盘序列号）**取 2 即通过**：换硬盘、重装系统不失效，换整机失效 |
| 台数限制 | 激活时服务端统计，第 N+1 台拒绝（断网按 `offline_grace_days` 宽限） |
| 联网作废 | 作废后：激活直接拒绝 + 导出/下载前即时校验 + 5 分钟周期校验；**按产品线隔离**；命中后档位真降；72h 未成功校验 → 禁导出（可试用） |
| 追溯 | 发码台账 + 激活上报（只存哈希，不存明文码/设备）+ 拦截回执 |
| 发码后台 | 手机浏览器可用：发码 / 查客户（看激活设备与版本）/ 作废·恢复 / **换绑·改台数·换发** / 转卖线索 |
| 接入体验 | 生成骨架 → 只改一份配置；`RevocationPolicy` 默认值即推荐值；不配服务端时行为与原离线版一致 |

### 五个核心概念

| 概念 | 含义 | 在代码里 |
|---|---|---|
| `Product` | 产品线（可单独卖的单元），有 `id` 与 `name` | `config.py: Product` |
| `Tier` | 档位，`value` 是写进码里的数字，`name` 只用于显示 | `config.py: Tier` |
| 授权码 | `PREFIX-XXXX-…` 8 段，客户粘贴到你的软件里 | `core/code.py` |
| 设备码 / 绑定串 | 客户软件的「授权」界面显示；绑定串（8 位 hex）发给你做死绑码 | `Guard.device_info()` → `display` / `token` |
| 台账 | 发码 / 作废 / 恢复 / 换发的追加式事件流（`licenses.jsonl`） | `data/licenses.jsonl` |

### 仓库长什么样

```
guardian/
├── guardian/
│   ├── config.py            ★ 配置契约（使用方只写 Config）
│   ├── core/                crypto.py / code.py / device.py
│   ├── client/
│   │   ├── guard.py         ★ 门禁（激活/校验/未授权策略/联网作废）
│   │   ├── revocation.py    作废名单拉取、缓存、离线宽限、拦截回执
│   │   └── store.py         授权持久化（config.json + .bak 自动备份）
│   ├── server/
│   │   ├── license_server.py  上报 + 台数 + GET /api/revoked + 拦截回执
│   │   └── admin_server.py    发码后台（发码/查客户/作废/换发/转卖线索）
│   └── tools/               issue.py（发码 CLI + new 脚手架） / scaffold.py
├── templates/               配置样例 / GUI 接入片段 / systemd unit
├── docs/                    DEPLOY / ARCHITECTURE / PITFALLS / SPEC / TEST_PLAN
├── tests/                   135 项自动化测试（4 套件）
└── HANDOFF-FOR-FRIEND-AI.md 本文件
```

---

## 3. 接入路线（二选一）

### 路线 A：纯本地授权（无服务器，约 5 分钟）

适合：先跑起来、暂时不要限台数和作废拦截。

```bash
# ① 在 guardian 仓库根目录，一行生成新项目骨架
python -m guardian.tools.issue new --dir ../我的新工具 --name "我的新工具" --prefix MYTOOL

# 生成结果（自包含，不需要 pip install）：
#   我的新工具/
#   ├── 我的新工具_config.py   ★ 唯一要改的文件
#   ├── .我的新工具_secret     独立密钥（勿入库、务必离线备份）
#   ├── guardian/              guardian 库拷贝
#   ├── example_guard.py       最小接入示例
#   └── .gitignore

# ② 改配置（见 §4），然后用示例自检
cd ../我的新工具
python example_guard.py

# ③ 发第一枚测试码（CLI 会自动找到 *_config.py）
python -m guardian.tools.issue gen --product 1 --tier 500 --customer "测试" --channel 自测
python -m guardian.tools.issue verify <上面的码>
```

### 路线 B：带服务端（限台数 + 联网作废 + 手机后台）

适合：真正对外卖。**先完成路线 A，再做 B**。详细 SOP（systemd / Nginx / Cloudflare / 备份）在仓库 `docs/DEPLOY.md`，这里只给关键点：

```bash
# 服务器上（先确认端口空闲，不抢已有服务）
ss -tlnp | grep -E ':3010|:3011'
sudo mkdir -p /opt/myapp/data && sudo chown -R "$USER" /opt/myapp
scp -r guardian/ myapp_config.py .myapp_secret user@server:/opt/myapp/

# 服务 1：上报 + 台数 + 作废名单（客户端用，只监听 127.0.0.1）
python -m guardian.server.license_server --port 3010 \
    --db /opt/myapp/data/license.db --ledger /opt/myapp/data/licenses.jsonl

# 服务 2：发码后台（自己手机用，只监听 127.0.0.1，经 Nginx/CF 隧道 + HTTPS 对外）
python -m guardian.server.admin_server --port 3011 --config myapp_config \
    --ledger /opt/myapp/data/licenses.jsonl --db /opt/myapp/data/license.db \
    --token-file /opt/myapp/data/.admin_token
```

然后在客户端配置里填 `report_endpoint="https://license.<域名>/api/report"`（吊销接口自动推导为同域 `/api/revoked`）。

**路线 B 的三条硬约束（踩了作废就形同虚设）：**

1. `license_server` 和 `admin_server` 必须指向**同一份** `licenses.jsonl`（否则后台作废了，客户端拉不到）。
2. 本机和服务器上的 `.xxx_secret` 的**密钥指纹必须一致**（否则服务端发的码客户端不认）：
   `python -c "from guardian.core import crypto; print(crypto.secret_fingerprint(crypto.load_secret('.xxx_secret') or b''))"`
3. 端口/目录/systemd 名各产品独立；同一台 VPS 已有 3010/3011 被占就换（如 3020/3021）。

**服务端接口一览：**

| 接口 | 用途 |
|---|---|
| `GET /health` | 健康检查 → `{"ok": true}` |
| `GET /summary` | 转卖线索汇总（一码多机 / 一机多码） |
| `POST /api/report` | 客户端激活上报 |
| `GET /api/revoked[?codes=A,B]` | 作废名单（从台账事件流即时计算；`voided` / `superseded` 均失效；`Cache-Control: no-store`） |
| `POST /api/revoked_ack` | 客户端拦截回执写入 `blocks` 表，后台管理页可见 |

---

## 4. 配置契约（唯一需要改的文件）

`<项目>_config.py` 必须叫这个名字（CLI 自动扫描 `*_config.py`）；导出一个 `CFG = Config(...)`。

```python
from guardian.config import (
    Config, Product, Tier, DevicePolicy, RevocationPolicy, UnlicensedPolicy,
)

CFG = Config(
    # ---------- 身份（★ 发过码后永不改）----------
    app_name="我的新工具",
    code_prefix="MYTOOL",                  # 3-8 位大写字母，全局唯一
    secret_file=".myapp_secret",           # 相对路径按当前工作目录解析（从项目目录启动即项目目录）

    # ---------- 业务（来自 §1 的回答）----------
    products=[
        Product(id=1, name="标准版",
                tiers=[Tier(value=500, name="轻量"), Tier(value=2000, name="专业")]),
        Product(id=2, name="附加模块", tiers=[]),   # 不分档产品（tiers 为空）
    ],

    # ---------- 策略 ----------
    device_policy=DevicePolicy(
        default_max_devices=1,             # 发码默认台数；None = 默认不限
        offline_grace_days=7,              # None=断网放行 / 0=断网拒绝 / N=宽限 N 天
        match_threshold=2,                 # 4 项取 2
    ),
    unlicensed=UnlicensedPolicy(
        capture_limit=50,                  # 0=不限；>0=未授权最多能处理多少
        allow_download=False,
        allow_export=False,
    ),

    # ---------- 服务端（留空 = 纯本地授权，作废只记账）----------
    report_endpoint="https://license.example.com/api/report",
    report_enabled=True,

    # ---------- 联网作废（默认值即推荐值，不用改）----------
    revocation=RevocationPolicy(
        endpoint="",                       # 留空 = 由 report_endpoint 推导
        interval_seconds=300,              # 后台周期校验 5 分钟
        action_max_age_seconds=60,         # 导出/下载前复用校验结果的最长秒数，超时当场校验
        offline_grace_hours=72,            # 超过 72h 未成功校验 → 禁导出（允许试用）
        cache_ttl_seconds=6 * 3600,        # 断网时最后一份成功名单的可用时长
        timeout_seconds=3.0,
        auto_start=True,                   # Guard 构造时自动起后台校验线程
    ),
)
```

**其他可选字段**：`home_dir`（配置/日志/状态放哪，默认 exe 同目录或库根目录）、`tier_label_fmt`（默认 `"{name}（{value}）"`）、`admin_port`、`report_enabled`。

### `offline_grace_days` 怎么选

| 值 | 含义 | 适合 |
|---|---|---|
| `None` | 断网一律放行 | 不想因网络问题被投诉 |
| `0` | 断网拒绝激活 | 防盗优先，但客户网络差会骂 |
| `N`（推荐 7） | 断网可用 N 天 | 折中 |

### 发出第一枚码后不可改的红线

`code_prefix`、各 `Product.id`、各 `Tier.value`、`DevicePolicy.components` 的顺序、密钥文件内容。
显示用的 `name`、`price`、备注等随你怎么改。

---

## 5. 客户端接入契约

```python
from guardian.client import Guard
from myapp_config import CFG

class MyApp:
    def __init__(self):
        self.guard = Guard(CFG, log_fn=self.push_log)   # ★ 全局只构造一次
        if self.guard.startup_warning:                    # 非空必须展示给用户
            self.push_log("warn", self.guard.startup_warning)

    def on_export(self):
        ok, msg = self.guard.check_action(1, "download")  # ★ 门禁放唯一出口函数开头
        if not ok:
            self.show_activate_dialog(msg)
            return
        self.do_export()

    def show_activate_dialog(self, hint=""):
        di = self.guard.device_info(wait=5)   # ★ 必须 wait，否则指纹没采完是空白
        print("设备码:", di["display"], " 绑定串:", di["token"])
        ok, msg = self.guard.activate(input("粘贴授权码: ").strip())
        print(msg)
```

### API 速查

| API | 用途 | 返回 |
|---|---|---|
| `Guard(CFG, log_fn=)` | 构造：载配置、恢复授权、预热指纹、启动作废周期校验 | Guard |
| `log_fn(level, text)` | 日志回调，**级别在前、文本在后**（`level` ∈ `info/ok/warn/error`）；不传则不记日志 | — |
| `.activate(code)` | 激活（作废码会被拒绝） | `(ok, msg)` |
| `.is_licensed(pid)` / `.any_licensed()` | 某产品线 / 任一产品线是否已授权 | bool |
| `.label(pid)` | 档位展示名；被作废时返回带「未授权（已作废）」字样 | str |
| `.check_action(pid, action)` | 门禁；`action` 如 `"download"` / `"export"` / `"use"` | `(ok, msg)` |
| `.unlicensed_capture_limit(pid)` | 未授权时能处理多少（0=不限） | int |
| `.device_info(wait=0)` | 设备码/绑定串（`wait=5` 等指纹就绪）；返回 `{ready, display, token, ...}` | dict |
| `.deactivate(pid=None)` | 清除授权 | bool |
| `.check_revocations()` | 立即拉一次作废名单 | `{product_id: reason}` |
| `.is_revoked(pid)` / `.revoked_reason(pid)` | 该产品线是否因作废被停用 / 原因 | bool / str |
| `.stop_revoke_watch()` | 退出前停掉后台校验线程（可选） | None |
| `.startup_warning` | 配置异常提示（非空 → 必须显示） | str |

### 四个必做

1. `startup_warning` 非空**必须展示**（否则客户以为码废了）。
2. 门禁放在**唯一出口函数**开头（导出/下载/生成成品的那个函数），不要散落在按钮事件里 —— 总有路径会绕过。
3. `Guard` 只构造一次（构造函数会读文件 + 起线程）。
4. 显示设备码用 `device_info(wait=5)`：构造后指纹在后台采集（约 1–2 秒），不传 `wait` 会拿到空白。

---

## 6. 发码与运营

### CLI（在项目目录里跑，自动找到 `*_config.py`）

```bash
python -m guardian.tools.issue init-key --secret .myapp_secret    # 生成密钥（脚手架已自动生成，勿重跑）
python -m guardian.tools.issue gen --product 1 --tier 500 \
    --customer "闲鱼昵称" --channel 闲鱼 --price 99 --max-devices 1  # 发码并写台账
python -m guardian.tools.issue gen --product 1 --tier 500 --device 3fa9c2e1  # 死绑单机（8 位绑定串）
python -m guardian.tools.issue verify <码>                        # 核验
python -m guardian.tools.issue ledger --find "闲鱼昵称"            # 查台账
python -m guardian.tools.issue export-key --secret .myapp_secret --out ./_key.py  # 构建期注入密钥（打包用）
```

### 手机发码后台（路线 B）

`admin_server` 启动后浏览器打开用 `.admin_token` 里的口令登录：`/` 发码、`/customers` 查客户（看激活设备/版本/拦截回执）、`/manage` 单个客户管理（改名/作废/恢复/**换绑·改台数·换发**）、`/suspect` 转卖追踪。
**换绑/改台数/重发一律走 `/reissue`**：沿用客户信息生成新码，旧码追加 `superseded` 事件 → 自动进作废名单 → 联网客户端停用旧码。不要把旧码直接删掉或手工改。

---

## 7. 联网作废：能拦与拦不住（必须原样转告朋友）

| 场景 | 结果 |
|---|---|
| v1.1.0+ 且联网的客户端 | ✅ 能拦：最长 5 分钟生效；点导出/下载前即时校验（默认复用 60s 内结果）；激活时直接拒绝。命中后**只停被作废码对应的产品线**，不连坐其它已购产品线，档位真降（`info()` → None，试用策略生效） |
| 断网 ≤ 6 小时 | ⚠️ 用最后一份成功名单（缓存）继续判 |
| 超过 72 小时没成功校验 | ⚠️ 禁导出/下载，允许试用；网络失败**不凭空封号** |
| 版本 < v1.1.0 | ❌ 没有吊销通道，拦不住 |
| 改 hosts 屏蔽接口域名的机器 | ❌ 拦不住（只能靠 72h 规则让导出不可用） |
| `report_endpoint` 留空（路线 A） | 作废只是台账标记，行为同 v1.0.0 |

机制要点：校验在**三处**发生 —— `Guard` 构造时的后台线程（每 `interval_seconds` = 300s）、`activate()`、`check_action()`（超 `action_max_age_seconds` 就当场同步拉一次，超时 `timeout_seconds`）。作废名单来源是**台账事件流**：`voided` / `superseded` 都算失效。拦截回执异步 `POST /api/revoked_ack`，失败静默（绝不阻断客户）。吊销接口地址**只从配置来，不读环境变量**（防劫持）。

---

## 8. 你必须守的规则

| 要做 | 不要做 |
|---|---|
| 只写配置文件，不改 `guardian/` 库代码 | ❌ 改 guardian 源码去适配项目（升级冲突、引入 bug） |
| 密钥文件放项目里并写进 `.gitignore`；提醒朋友离线备份 | ❌ 把密钥写进代码 / 提交 git / 传给第三方 |
| 每个项目独立 `code_prefix` + 独立密钥 | ❌ 复用 `SPHDL` 或别的项目的前缀/密钥 |
| 门禁放在唯一出口函数开头 | ❌ 门禁只放在按钮事件里 |
| 显示 `startup_warning`、`device_info(wait=5)` | ❌ 静默忽略启动警告 / 不传 wait 显示空设备码 |
| `Guard` 只构造一次 | ❌ 每个页面/线程各构造一个 |
| 上报/回执失败静默（库已内置） | ❌ 网络失败时弹窗吓客户 |
| 用 `/reissue` 换绑/改台数 | ❌ 手改台账、删旧码记录 |
| 对朋友如实说明「作废拦不住哪三类」 | ❌ 宣称「一作废就百分百停用」 |

**如果按本文某一步走不通，先查仓库 `docs/PITFALLS.md`（27 条真实踩坑），仍不通就**明确报告**，不要自己绕过去。

---

## 9. 验收清单（全部通过才算接完）

```
□ 1  模块可导入              python -c "from guardian import Config; print('ok')"
□ 2  配置正确                python -c "from myapp_config import CFG; print([(p.id,p.name) for p in CFG.products])"
□ 3  密钥存在可读             python -c "from guardian.core import crypto; from myapp_config import CFG; print(bool(crypto.load_secret(CFG.secret_file)))"
□ 4  能发码、能核验           issue gen ... → issue verify <码>
□ 5  未授权门禁拒绝           check_action(pid,'download')[0] is False
□ 6  激活后门禁放行           activate(code) → check_action(...)[0] is True
□ 7  配置损坏能恢复           激活后确认 config.json.bak 存在；写坏 config.json 再构造 Guard → is_licensed 仍 True
□ 8  密钥不在版本控制          git status --short 无 secret/_key.py；.gitignore 含它们
□ 9  （B）公网健康检查 200     curl -s https://license.<域名>/health
□ 10 （B）作废名单可访问       curl -s https://license.<域名>/api/revoked  → {"ok": true, "revoked": [...], "count": ...}
□ 11 （B）作废端到端：后台作废测试码 → 客户端 check_action 被拒 → 后台 /manage 出现拦截回执
□ 12 （B）换发端到端：/reissue 发新码 → 旧码进 /api/revoked → 新码可激活
□ 13 （A）report_endpoint 为空时不会因「从未联网校验」拒绝导出
```

跑一遍库自带测试确认环境没被改坏：`python tests/test_integration.py`（49）、`test_server.py`（16）、`test_admin.py`（32）、`test_revocation.py`（38）—— 合计应 **135/135** 通过。

---

## 10. 排障速查

| 现象 | 最可能的原因 | 查哪里 |
|---|---|---|
| `ModuleNotFoundError: guardian` | 不在项目目录运行，或没拷贝/安装库 | 项目目录下应有 `guardian/`；或 `pip install -e <guardian仓库>` |
| CLI 找不到配置 | 配置没叫 `<名字>_config.py` 或不在当前目录 | `issue gen --config myapp_config` 显式指定 |
| 服务端发的码客户端说无效 | 两边密钥不同 / 码过期 / 产品线不匹配 | 两边跑 `secret_fingerprint` 比对；`issue verify <码>` |
| 后台作废了但客户端还能导出 | 两个服务没用同一份 ledger；或域名被 CDN 缓存；或客户端 < v1.1.0 | 核对 `--ledger` 参数；`curl -i .../api/revoked` 看 `Cache-Control: no-store`；客户端日志 |
| 设备码显示空白 | 没传 `wait` | 改 `device_info(wait=5)` |
| 客户换电脑后激活失败 | 台数已满 / 码死绑了旧绑定串 | 后台 `/manage` → 换发（`/reissue`） |
| 「授权丢了」 | `config.json` 被删或写坏 | 库自动读 `config.json.bak` 恢复；`startup_warning` 会提示 |
| 日志回调没输出/报参数错 | 回调签名写反了 | guardian 是 `log_fn(level, text)`，级别在前 |

---

## 11. 接完以后你要交给朋友的

1. **密钥指纹**（8 位 hex）与密钥文件位置 + 离线备份提醒；
2. 怎么发码（CLI 命令，或后台地址 + 登录口令保管方式）；
3. 客户怎么看自己的设备码/绑定串（你的软件「授权」界面上要显示）；
4. 在他的项目 README 里记下：`code_prefix`、密钥位置、产品线/档位表；
5. 若走了路线 B：端口、域名、systemd 服务名、两个服务共用的 ledger 路径、备份 cron。

---

## 12. 参考文档索引（都在仓库里）

| 想了解 | 看这里 |
|---|---|
| 把 guardian 接进已有项目（更细的步骤版） | `INTEGRATION-FOR-AI.md` |
| 部署服务端到自己的服务器（systemd/Nginx/CF/备份/安全清单） | `docs/DEPLOY.md` |
| 联网作废的数据流与设计理由 | `docs/ARCHITECTURE.md` §六 |
| 已知的 27 个坑（接入前建议扫一眼） | `docs/PITFALLS.md` |
| 完整能力规格 / 测试计划 / 进度 | `docs/SPEC.md` / `docs/TEST_PLAN.md` / `docs/PROGRESS.md` |
| 版本变更 | `CHANGELOG.md` |
| 人类向的快速上手 | `README.md` |

---

## 附：最小可运行示例（30 行）

```python
# demo_config.py
from guardian.config import Config, Product, Tier, DevicePolicy, UnlicensedPolicy
CFG = Config(
    app_name="DemoTool", code_prefix="DEMOT", secret_file=".demot_secret",
    products=[Product(id=1, name="标准版", tiers=[Tier(100, "基础"), Tier(500, "专业")])],
    device_policy=DevicePolicy(default_max_devices=1, offline_grace_days=7),
    unlicensed=UnlicensedPolicy(capture_limit=20, allow_download=False),
)
```

```python
# demo.py
from guardian.client import Guard
from demo_config import CFG

g = Guard(CFG, log_fn=lambda level, text: print(f"[{level}] {text}"))
if g.startup_warning:
    print("⚠", g.startup_warning)
if not g.is_licensed(1):
    di = g.device_info(wait=5)
    print("设备码:", di["display"], "绑定串:", di["token"])
    print(g.activate(input("粘贴授权码: ").strip()))
ok, msg = g.check_action(1, "download")
print("能否导出:", ok, msg)
```

```bash
python -m guardian.tools.issue new --dir ../demo --name "DemoTool" --prefix DEMOT
# 改 ../demo/demo_config.py 后用 ../demo/example_guard.py 跑
```

---

*guardian v1.1.0 ｜ 本文与仓库实现（commit `890f812`）对齐 ｜ 2026-12-16*
