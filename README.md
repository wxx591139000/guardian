# guardian — 通用授权防护体系

> 给任何**离线桌面工具**套用的授权 + 防盗组件。纯标准库，零第三方依赖。
> 从 sphdl（微信视频号下载器）的真实商业验证里提炼：11 个客户报障 bug、
> 6 次版本迭代、真实客户交易跑通。

---

## 📖 先读哪份

| 你是 | 读这个 |
|---|---|
| **AI 助手帮别的项目接入** | **`INTEGRATION-FOR-AI.md`** ← 步骤化 + 自检清单 + 易错点 |
| 人类，想快速上手 | 本文（下面的「快速开始」） |
| 想了解设计理由 | `docs/ARCHITECTURE.md` |
| 想知道有哪些坑 | `docs/PITFALLS.md`（21 条） |

---

## 它解决什么问题

你做了个离线工具想卖，但担心：

| 担心 | guardian 的答案 |
|---|---|
| 客户把软件传给别人用 | **设备绑定**（4 项取 2，换硬盘/重装系统不失效） |
| 一个码到处用 | **限 N 台**（服务器统计，超限拒绝激活） |
| 客户要求"我家里两台都要用" | **按台数卖**（1/2/3/5/10/不限） |
| 有人破解后免费传 | 做不到完全防住，但**能追溯是谁泄露的**（水印 + 上报 + 台账） |
| 源码被人看到 | **密钥构建期注入**，拿到源码也造不出码 |
| 客户激活后说"授权丢了" | **配置自动备份 + 损坏恢复 + 明确告知** |
| 客户换电脑要求重发 | **后台一键换绑/加台数**，不用重填客户信息 |

---

## 三层防护 + 一层追溯

```
第 1 层  授权码        HMAC 签名，伪造不了
第 2 层  设备绑定      4 项取 2，换硬盘/重装都不失效，换整机拒绝
第 3 层  台数上限      激活时服务器统计，第 N+1 台拒绝
第 4 层  追溯          水印(截图带设备码) + 激活上报 + 发码台账
```

**前三层是"锁"，第四层是"眼睛"。锁能被撬，眼睛摘不掉。**

实际运营中，知道"是谁泄露的"往往比"拦住他"更有价值。

---

## 快速开始（3 分钟）

### ① 安装

```bash
cd ~/guardian
pip install -e .          # 或直接把 guardian/ 目录拷进你的项目
```

### ② 写配置文件 `myapp_config.py`

```python
from guardian.config import Config, Product, Tier, DevicePolicy, UnlicensedPolicy

CFG = Config(
    app_name="我的工具",
    code_prefix="MYAPP",              # 4-8 个大写字母，避免与别人撞
    secret_file=".myapp_secret",

    products=[
        Product(id=1, name="基础版",
                tiers=[Tier(100, "轻量"), Tier(500, "标准")]),
        Product(id=2, name="高级版",
                tiers=[Tier(2000, "旗舰"), Tier(20000, "至尊")]),
    ],

    device_policy=DevicePolicy(
        default_max_devices=1,        # 发码默认限 1 台
        offline_grace_days=7,         # 断网宽限 7 天
    ),
    unlicensed=UnlicensedPolicy(
        capture_limit=50,             # 未授权可试用 50 个
        allow_download=False,         # 但不能导出成品
    ),
)
```

### ③ 生成密钥（**只做一次，务必备份**）

```bash
python -m guardian.tools.issue init-key --secret .myapp_secret
```

> ⚠️ 立即把 `.myapp_secret` 备份到 U 盘 + 网盘 + 密码管理器。
> **丢失后所有已发出的码都无法再生成或更换。**

### ④ 客户端接入（3 行）

```python
from guardian.client import Guard

g = Guard(CFG, log_fn=self.push_log)       # 读配置、恢复授权、后台预热指纹
ok, msg = g.activate(code)                 # 激活
ok, msg = g.check_action(1, "download")    # 门禁
```

### ⑤ 发码

```bash
# 命令行
python -m guardian.tools.issue gen --product 1 --tier 500 \
    --customer "闲鱼昵称" --channel 闲鱼 --price 99 --max-devices 1

# 或启动手机后台
python -m guardian.server.admin_server --port 3011 --config myapp_config
```

---

## 部署（VPS + 手机发码）

```bash
# 1) 上报服务（客户端激活时用）
python -m guardian.server.license_server --port 3010 --db /opt/myapp/data/license.db

# 2) 发码后台（你手机用）
python -m guardian.server.admin_server --port 3011 \
    --config myapp_config --ledger /opt/myapp/data/licenses.jsonl \
    --db /opt/myapp/data/license.db
```

配好 Cloudflare 隧道（`license.example.com` → 3010，`admin.example.com` → 3011）。

**零影响纪律**：新端口 + 新目录 + 独立 systemd + 纯标准库，
绝不动服务器上已有的服务。

---

## 目录结构

```
guardian/
├── guardian/
│   ├── config.py            ★ 配置契约（使用方只写这个）
│   ├── core/
│   │   ├── crypto.py        密钥、HMAC、混淆、hash16
│   │   ├── code.py          四种码型生成/校验
│   │   └── device.py        设备指纹（4 项取 2 / 多平台）
│   ├── client/
│   │   ├── guard.py         ★ 门禁（激活/校验/未授权策略）
│   │   └── store.py         配置持久化（.bak 自动备份）
│   ├── server/
│   │   ├── license_server.py  上报 + 台数统计
│   │   └── admin_server.py     发码后台（手机可用）
│   └── tools/
│       └── issue.py         发码 CLI + 台账
├── templates/               新项目接入脚手架
├── docs/                    客户文档模板
├── references/              深度说明（设计理由 / 踩坑）
└── tests/                   自动化测试
```

---

## 核心设计决策（每一条都是踩过坑才有的）

| 决策 | 为什么 |
|---|---|
| **码型版本只增不减** | 已售客户的码永远不能失效（红线） |
| **档位数值与名字分离** | 改名不影响已发出的码 |
| **4 项取 2 而非整串哈希** | 换硬盘/重装系统不失效，减少售后 |
| **限台数走服务端统计** | 纯离线做不到"A 机不知道 B 机" |
| **服务器不可达时放行** | 不能因网络问题拦正版客户（可配宽限期） |
| **配置自动 .bak + 损坏恢复** | "授权丢了"其实往往是配置文件被删 |
| **作废只记账不拦截** | 离线软件无法远程失效，必须对客户讲清楚 |
| **密钥构建期注入** | 源码公开也造不出码 |
| **上报失败静默** | 绝不阻断客户使用 |

---

## 边界（明确不做的事）

| 不做 | 理由 |
|---|---|
| 联网心跳 / 定期校验 | 隐私与体验问题，且易被屏蔽 |
| 代码加壳 / 强混淆 | PyInstaller 已够；过度防护成本 > 收益 |
| 硬件级绑定（TPM） | 换机体验极差，差评风险大 |
| 强制在线激活 | 差评风险 > 防盗收益 |
| 追踪用户使用行为 | 隐私红线（PIPL） |

> **核心认知：过度反盗版造成的差评与退款损失，
> 常超过挽回的盗版损失。**（IDM 是反面教材）

---

## 测试

```bash
python tests/test_integration.py   # 49 项：密钥/码型/绑定/持久化/门禁
python tests/test_server.py        # 16 项：上报/台数/转卖线索/HTTP
python tests/test_admin.py         # 22 项：发码/查客户/管理/追踪
```

---

## 许可证

内部使用。按项目需要修改。
