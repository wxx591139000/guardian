# guardian — 通用的离线软件授权 / 加密 / 发码模块

> 给任何**桌面/CLI 工具**套用的授权防护组件：授权码 + 设备绑定 + 台数限制 +
> 联网作废拦截 + 追溯 + 手机发码后台。**纯 Python 标准库，零第三方依赖。**
>
> 从真实商业验证（视频号下载器 sphdl：11 个客户报障 bug、多次迭代、真实交易）里提炼。
> 每个新产品只要**生成骨架 → 改一份配置**就能用，不碰库代码。

当前版本：**v1.1.0**（变更见 [`CHANGELOG.md`](CHANGELOG.md)）

---

## 📖 先读哪份

| 你是 | 读这个 |
|---|---|
| **要把整套体系交给朋友 / 交给朋友的 AI 接手** | [`HANDOFF-FOR-FRIEND-AI.md`](HANDOFF-FOR-FRIEND-AI.md) ← 自包含交接文档（含要问清的 6 个问题、路线 A/B、验收清单） |
| **AI 助手帮别的项目接入** | [`INTEGRATION-FOR-AI.md`](INTEGRATION-FOR-AI.md) ← 步骤化 + 自检清单 + 易错点 |
| 人类，想快速上手 | 本文（下面的「快速开始」） |
| 要把服务端部署到朋友/自己的服务器 | [`docs/DEPLOY.md`](docs/DEPLOY.md) |
| 想了解设计理由 | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) |
| 想知道有哪些坑 | [`docs/PITFALLS.md`](docs/PITFALLS.md)（27 条） |

---

## 它解决什么问题

你做了个离线工具想卖，但担心：

| 担心 | guardian 的答案 |
|---|---|
| 客户把软件传给别人用 | **设备绑定**（4 项取 2，换硬盘/重装系统不失效） |
| 一个码到处用 | **限 N 台**（服务器统计，超限拒绝激活） |
| 客户要求"我家里两台都要用" | **按台数卖**（1/2/3/5/10/不限） |
| 退款后客户继续用 | **联网作废**（作废后客户端停止导出/下载，激活时直接拒绝） |
| 有人破解后免费传 | 做不到完全防住，但**能追溯是谁泄露的**（水印 + 上报 + 台账） |
| 源码被人看到 | **密钥构建期注入**，拿到源码也造不出码 |
| 客户激活后说"授权丢了" | **配置自动备份 + 损坏恢复 + 明确告知** |
| 客户换电脑/要加台数 | **后台换发新码**（沿用客户信息，旧码自动作废） |

---

## 三层防护 + 一层追溯 + 一层作废

```
第 1 层  授权码        HMAC 签名，伪造不了
第 2 层  设备绑定      4 项取 2，换硬盘/重装都不失效，换整机拒绝
第 3 层  台数上限      激活时服务器统计，第 N+1 台拒绝
第 4 层  追溯          水印 + 激活上报 + 发码台账 + 拦截回执
第 5 层  联网作废      作废名单下发，客户端导出/下载前 + 周期校验（v1.1.0 新增）
```

**前几层是"锁"，第 4 层是"眼睛"。锁能被撬，眼睛摘不掉。**
实际运营中，知道"是谁泄露的"往往比"拦住他"更有价值。

### 联网作废的边界（必须如实告诉客户/运营）

- ✅ **能拦**：v1.1.0+ 且能联网的客户端 —— 作废后最长 5 分钟生效；点导出/下载前会即时校验；激活时直接拒绝。命中后按**产品线**停下，不连坐其它已购产品线。
- ⚠️ **有限拦**：断网时用 6 小时内成功拉取的名单缓存；超过 **72 小时**没成功校验过 → 禁止导出/下载（试用/预览不受影响），不会给「永久离线」留门。
- ❌ **拦不住**：低于 v1.1.0 的旧客户端（代码里没有吊销通道）、长期离线且未升级的旧缓存、改 hosts 屏蔽接口的机器。

> 没有配置服务端（`report_endpoint` 留空）时，作废仍然只是台账标记，行为与 v1.0.0 完全一致。

---

## 快速开始（3 分钟）

### ① 一行生成新项目骨架（推荐）

```bash
# 在 guardian 仓库根目录：
python -m guardian.tools.issue new --dir ../我的新工具 --name "我的新工具" --prefix MYTOOL
```

会生成一个自包含目录：

```
我的新工具/
├── 我的新工具_config.py     ★ 唯一需要改的文件
├── .我的新工具_secret       独立密钥（勿入库、务必备份）
├── guardian/                guardian 库拷贝（无需 pip 安装）
├── example_guard.py         最小接入示例（跑起来就能看到门禁/激活）
└── .gitignore
```

> `code_prefix` 每个产品必须独立（3-8 位大写字母，不能复用 `SPHDL`）；
> 密钥每个产品必须独立；**发出第一个码后 `code_prefix` / 档位 `value` / 产品 `id` 永不能改**。

### ② 改配置 `我的新工具_config.py`

```python
from guardian.config import (
    Config, Product, Tier, DevicePolicy, RevocationPolicy, UnlicensedPolicy,
)

CFG = Config(
    app_name="我的新工具",
    code_prefix="MYTOOL",              # ★ 全局唯一，发出过码后永不改
    secret_file=".我的新工具_secret",

    products=[
        Product(id=1, name="标准版",
                tiers=[Tier(value=100, name="基础"), Tier(value=500, name="专业")]),
        # Product(id=2, name="高级版", tiers=[Tier(value=2000, name="旗舰")]),
    ],

    device_policy=DevicePolicy(
        default_max_devices=1,         # 发码默认限 1 台
        offline_grace_days=7,          # 断网激活宽限 7 天
    ),
    unlicensed=UnlicensedPolicy(
        capture_limit=50,              # 未授权可试用 50 个
        allow_download=False,          # 但不能导出成品
        allow_export=False,
    ),

    report_endpoint="https://license.example.com/api/report",   # 留空 = 纯本地授权
    revocation=RevocationPolicy(),     # 填了服务端就自动生效；默认值即推荐值
)
```

### ③ 发码（命令行或手机后台）

```bash
# 命令行（在项目目录里执行）
python -m guardian.tools.issue gen --product 1 --tier 500 \
    --customer "闲鱼昵称" --channel 闲鱼 --price 99 --max-devices 1

# 或启动发码后台（手机浏览器可用，部署见 docs/DEPLOY.md）
python -m guardian.server.admin_server --port 3011 --config 我的新工具_config
```

### ④ 客户端接入（3 行）

```python
from guardian.client import Guard

g = Guard(CFG, log_fn=self.push_log)        # 读配置、恢复授权、预热指纹、启动作废周期校验
ok, msg = g.activate(code)                  # 激活（作废码会被拒绝）
ok, msg = g.check_action(1, "download")     # 门禁（导出/下载前会即时校验作废名单）
```

接入细节与 10 项自检 → [`INTEGRATION-FOR-AI.md`](INTEGRATION-FOR-AI.md)

---

## 服务端部署（可选，但要做「限台数 + 联网作废」就必需）

```bash
# 1) 上报 + 作废名单服务（客户端激活/校验用）
python -m guardian.server.license_server --port 3010 \
    --db /opt/myapp/data/license.db --ledger /opt/myapp/data/licenses.jsonl

# 2) 发码后台（你手机用，全站登录）
python -m guardian.server.admin_server --port 3011 \
    --config 我的新工具_config --ledger /opt/myapp/data/licenses.jsonl \
    --db /opt/myapp/data/license.db --token-file /opt/myapp/data/.admin_token
```

两个服务都**只监听 127.0.0.1**，经 Nginx/Caddy 或 Cloudflare 隧道对外，域名走 HTTPS。
完整的零影响部署步骤、systemd unit、验证命令、备份清单 → [`docs/DEPLOY.md`](docs/DEPLOY.md)。

---

## 目录结构

```
guardian/
├── guardian/
│   ├── config.py            ★ 配置契约（使用方只写 Config）
│   ├── core/
│   │   ├── crypto.py        密钥、HMAC、混淆、hash16
│   │   ├── code.py          四种码型生成/校验（v1–v4，旧码永不失效）
│   │   └── device.py        设备指纹（4 项取 2 / Win·Linux·macOS）
│   ├── client/
│   │   ├── guard.py         ★ 门禁（激活/校验/未授权策略/联网作废）
│   │   ├── revocation.py    联网作废名单拉取、缓存、离线宽限、拦截回执
│   │   └── store.py         配置持久化（.bak 自动备份）
│   ├── server/
│   │   ├── license_server.py  上报 + 台数统计 + GET /api/revoked + 拦截回执
│   │   └── admin_server.py    发码后台（手机可用：发码/查客户/作废/换发/转卖追踪）
│   └── tools/
│       ├── issue.py         发码 CLI + 台账 + new 脚手架入口
│       └── scaffold.py      新项目骨架生成器
├── templates/               配置样例 / GUI 接入片段 / systemd unit
├── docs/                    DEPLOY / ARCHITECTURE / PITFALLS / SPEC / TEST_PLAN
└── tests/                   135 项自动化测试
```

---

## 核心设计决策（每一条都是踩过坑才有的）

| 决策 | 为什么 |
|---|---|
| **码型版本只增不减** | 已售客户的码永远不能失效（红线） |
| **档位数值与名字分离** | 改名不影响已发出的码 |
| **4 项取 2 而非整串哈希** | 换硬盘/重装系统不失效，减少售后 |
| **限台数走服务端统计** | 纯离线做不到"A 机不知道 B 机" |
| **服务器不可达时放行激活** | 不能因网络问题拦正版客户（可配宽限期） |
| **配置自动 .bak + 损坏恢复** | "授权丢了"其实往往是配置文件被删 |
| **作废靠联网名单，且只有"证明作废"才拦** | 不因网络失败凭空封号；但导出前校验 + 超 72h 离线只读 → 不给永久离线留门 |
| **作废按产品线隔离、命中后档位真降** | 一条赠送码作废不能连坐客户买的其它产品；UI 不能"已作废仍显示旗舰" |
| **密钥构建期注入** | 源码公开也造不出码 |
| **上报/回执失败静默** | 绝不阻断客户使用 |

---

## 边界（明确不做的事）

| 不做 | 理由 |
|---|---|
| 强制联网心跳（内部逐项追踪） | 隐私与体验问题，且易被屏蔽 |
| 代码加壳 / 强混淆 | PyInstaller 已够；过度防护成本 > 收益 |
| 硬件级绑定（TPM） | 换机体验极差，差评风险大 |
| 强制在线激活 | 差评风险 > 防盗收益 |
| 追踪用户使用行为 | 隐私红线（PIPL） |

> **核心认知：过度反盗版造成的差评与退款损失，常超过挽回的盗版损失。**（IDM 是反面教材）

---

## 测试

```bash
cd guardian
python tests/test_integration.py   # 49 项：密钥/码型/绑定/持久化/门禁
python tests/test_server.py        # 16 项：上报/台数/转卖线索/HTTP
python tests/test_admin.py         # 32 项：发码/查客户/管理/作废/换发/拦截回执
python tests/test_revocation.py    # 38 项：联网作废/按产品线隔离/离线宽限/脚手架
# 合计 135 项，全部通过后再发布
```

---

## 许可证

内部使用。按项目需要修改。
