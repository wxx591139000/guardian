# ARCHITECTURE — guardian 技术架构

> 版本：v1.1.0 ｜ 更新：2026-12-16（v1.0.0 建于 2026-10-20）

---

## 一、模块划分

```
┌─────────────────────────────────────────────────────────┐
│                     使用方项目                            │
│  ┌────────────────────────────────────────────────┐     │
│  │  myapp_config.py   ← 唯一要写的文件            │     │
│  │  CFG = Config(products=[...], device_policy=...)│     │
│  └────────────────────────────────────────────────┘     │
│                        ↓                                 │
│  ┌────────────────────────────────────────────────┐     │
│  │  guardian.client.Guard    ← 门禁              │     │
│  │   activate() / check_action() / device_info()  │     │
│  └────────────────────────────────────────────────┘     │
└─────────────────────────────────────────────────────────┘
                         ↓ 依赖
┌─────────────────────────────────────────────────────────┐
│                    guardian 库                            │
│                                                          │
│  config.py ── 配置契约（Product/Tier/Policy）             │
│      ↓                                                   │
│  core/                                                   │
│   ├── crypto.py   密钥、HMAC、混淆、hash16               │
│   ├── code.py     四种码型生成/校验（依赖 crypto）        │
│   └── device.py   设备指纹（独立）                        │
│      ↓                                                   │
│  client/                                                 │
│   ├── store.py    配置持久化 + .bak 备份                  │
│   └── guard.py    门禁（依赖上面全部）                    │
│                                                          │
│  server/                                                 │
│   ├── license_server.py  上报 + 台数统计（独立）          │
│   └── admin_server.py    发码后台（依赖 license_server）  │
│                                                          │
│  tools/issue.py   发码 CLI + 台账                         │
└─────────────────────────────────────────────────────────┘
```

**依赖方向严格单向**：core ← client ← 使用方；server 独立可分离部署。

---

## 二、数据流

### 2.1 发码（作者侧）

```
作者 → admin_server.page_new (填表单)
     ↓ POST /gen
     → crypto.load_secret(cfg.secret_file)      读密钥
     → codemod.make_code(prefix, tier, ...)     生成码
     → 追加到 licenses.jsonl                    记台账
     ↓ 303 redirect /?code=XXX
     作者复制码发给客户
```

### 2.2 激活（客户侧）

```
客户粘码 → Guard.activate(code)
     ↓
  ① codemod.verify_code()       格式/签名/档位
  ② cfg.product_of()            产品线已知？
  ③ device.check_device()       设备绑定匹配？（若是绑定码）
  ④ Guard.check_device_limit()  台数超限？（联网问服务端）
     ↓ POST /api/report
     server.record()  →  先入库再判定  →  返回 allowed
  ⑤ store.set_code() + save()   落盘（含 .bak）
     ↓
  后台线程 _report_activation()  异步上报，失败静默
```

### 2.3 启动（每次）

```
Guard.__init__
     ↓
  cfg 校验 → codemod.init_tier_table()  幂等初始化档位表
     ↓
  device.warm_up_async()    ★ 后台线程采集指纹，不阻塞
     ↓
  Store.load()              读配置，失败则从 .bak 恢复
     ↓
  self.startup_warning = store.load_error
     ↓
  使用方：若非空 → 弹窗告知
```

### 2.4 查客户（作者侧）

```
作者搜客户 → admin_server.page_customers
     ↓
  _merged()              台账事件流 → 当前状态
     ↓
  _devices_of(code)      ★ 用 h16(码) 查上报库
     ↓  （这是"查客户看不到设备"的修复点）
  LS.devices_of_code()   →  [{device_hash, version, first_seen, ...}]
     ↓
  渲染「已激活 N/M 台」+ 设备明细（含客户端版本）
```

---

## 三、关键技术决策

### 3.1 为什么码型版本只增不减

```
v1: tier
v2: tier + product
v3: tier + days + product + dev4     ← 死绑
v4: tier + days + product + maxdev   ← 限台
```

**新增能力时加新版本，旧版本的 verify 分支永久保留。**

原因：客户手上的码是 v1/v2 发的，如果删掉 v1 校验分支，
他们的码立刻失效 → 退款 + 差评。

代价：代码里长期维护 4 条校验分支。
收益：**已售客户的信任**。

### 3.2 为什么用 Crockford Base32

| 方案 | 问题 |
|---|---|
| Base64 | 含 `+/=`，URL 和人工抄写都麻烦 |
| 普通 Base32（RFC4648） | 含 I O 0 1 等易混字符 |
| **Crockford Base32** | 去掉 I L O U，只剩 32 个无歧义字符 |

实测码长：v1 35 字符 / v2 38 / v3 45 / v4 40（含前缀和连字符），
微信/短信传抄不会出错。

### 3.3 为什么设备指纹要"4 项取 2"

**早期做法（错的）**：`SHA256(cpu|board|disk)` 拼成一串。

问题：客户换一块硬盘 → 整串全变 → 绑定码立刻失效 → 售后爆炸。

**行业做法**（JetBrains/Cryptlex/Keygen/万兴/Foxit）：
取 3~5 项独立分量，允许 N 项不匹配。

本项目 4 项取 2：

| 场景 | 匹配项 | 结果 |
|---|---|---|
| 换硬盘 | 3 项 | ✅ 通过 |
| 换主板 | 3 项 | ✅ 通过 |
| 重装系统 | 3 项（只 MachineGuid 变） | ✅ 通过 |
| 换整机 | 0 项 | ❌ 拒绝 |

### 3.4 为什么限台数必须走服务端

纯客户端**做不到**：A 机器不知道 B 机器有没有用过这个码。

```
方案 A：码里写"允许 3 台" → 客户端无法统计已用几台 → 形同虚设
方案 B：激活时问服务器     → 服务器统计 devices 数量 → 能真正拦住
```

所以必须有服务端。代价是断网时无法判定 → 用 `offline_grace_days` 策略。

### 3.5 为什么断网要放行（可配）

**严格派**：断网拒绝 —— 防盗最严，但客户网络波动就激活不了 → 差评。

**宽松派**：断网放行 —— 体验最好，但可以断网激活多台。

**本项目默认折中**：`offline_grace_days=7` —— 断网可用 7 天，
之后必须联网验证一次（由使用方实现定期复验）。

> 参考：JetBrains 也是断网宽限而非锁死。

### 3.6 为什么配置要自动 .bak

**真实事故**（sphdl 客户报障）："重启后授权丢失了"

排查发现**不是授权失效**，而是：
- `config.json` 写入时断电 → JSON 截断
- 或被杀软/清理工具误删

旧实现：整个 `json.loads` 包一个 try → 异常就回默认档（=未授权），**一个字都不提示**。

修复三条：
1. `save()` 成功后 `copy2` 到 `.bak`
2. `load()` 三条失败路径分别处理（文件不存在 / JSON 损坏 / 双坏）
3. 启动时 `load_error` 非空 → **弹窗**，且必写「同一个码可重复激活，不会失效」

**核心认知：静默降级 = 把所有环境问题伪装成"功能失效"。**

### 3.7 为什么台账是 append-only

```
正常发码    → 一行完整记录
改客户名    → 追加 {"event":"customer_edit", ...}
作废/恢复   → 追加 {"event":"voided"/"restored", ...}
改档位      → 新码一行 + 旧码追加 {"event":"superseded", ...}
```

好处：
- 审计完整（谁在什么时候改了什么）
- 不会并发写冲突丢数据
- 改错了能从历史恢复

代价：需要三个归并函数（缺一个界面就错）：

| 函数 | 漏掉的后果 |
|---|---|
| `merged_rows()` | 事件被当成独立客户，列表出现 8 个"客户" |
| `status_of()` | 作废/恢复无法反复切换 |
| `find_row()` | 改名后升级，新码退回旧名 |

### 3.8 为什么密钥要构建期注入

```
开发时：.myapp_secret 文件（不入库）
    ↓ export-key
构建时：_key.py（混淆后的字节串，不入库）
    ↓ PyInstaller
发布时：编译进 exe（用户看不到源码）
```

**关键保证**：源码里没有密钥 → 别人拿到源码也造不出码。

这条有专门测试（`test_integration.py` G4）：删掉 `_key.py` 后
真码也校验失败、也生成不了新码。

---

## 四、部署架构

```
                     公网
                       ↓
              Cloudflare 隧道
              ┌────────┴────────┐
    license.example.com    admin.example.com
              ↓                    ↓
      127.0.0.1:3010        127.0.0.1:3011
    license_server.py      admin_server.py
              ↓                    ↓
    /opt/myapp/data/license.db  licenses.jsonl
```

**零影响纪律**（部署到已有服务的 VPS）：

| 措施 | 目的 |
|---|---|
| 新端口（先 `ss -tlnp` 确认空闲） | 不抢现有服务端口 |
| 新目录 `/opt/<name>/` | 不污染现有目录 |
| 独立 systemd unit | 挂掉不影响别人 |
| `MemoryMax=128M` | 内存暴涨不拖垮整机 |
| 纯标准库 | 不动 pip 环境 |
| 改 cloudflared 前备份 config.yml | 隧道配错能回滚 |

---

## 五、性能

| 操作 | 耗时 | 备注 |
|---|---|---|
| 设备指纹首次采集 | 1839ms | 单条 PowerShell 一次拿全 4 项 |
| 设备指纹缓存命中 | 0ms | 内存缓存 |
| 授权码生成 | ~1ms | |
| 授权码校验 | ~1ms | |
| 服务端上报 | ~50ms | 含网络 |
| 台账查询（100 条） | ~5ms | |

**关键优化**：指纹采集必须在后台线程，否则 GUI 启动卡 2 秒。

---

## 六、联网作废（v1.1.0）

### 数据流

```
后台 /void 或 /reissue → licenses.jsonl 追加 voided / superseded
                                   │
license_server  GET /api/revoked?codes=…   ← 从台账事件流即时计算（取每码最后状态）
                                   │  Cache-Control: no-store
客户端 Guard:
  __init__（auto_start） → 后台线程每 interval_seconds(300) 拉一次
  activate(code)         → 拉一次（含候选码）；命中则拒绝激活
  check_action(pid, 'download' / 'export')
        ├ 已标记作废 → 拒绝（并异步上报 /api/revoked_ack）
        ├ last_ok_ts 超过 action_max_age_seconds(60) → 当场拉一次再判
        └ 超过 offline_grace_hours(72) 未成功校验 → 拒绝导出（试用照常）
  命中映射：code → product（本地 store 或 verify_code）
        → _revoked_products{pid: reason} → info(pid)=None（档位真降）
```

### 关键设计（对应 sphdl 2026-12-13 作废机制审计 D1–D5）

| 审计发现 | guardian v1.1.0 的做法 |
|---|---|
| D1 最长 30 分钟空窗 | 激活时 + 导出/下载前（60s 复用窗口）+ 5 分钟周期，三处校验 |
| D2 命中后档位不降 | `Guard.info()` 对被作废产品线返回 None → `is_licensed()=False`、试用额度生效 |
| D3 能力不回收 | guardian 无 caps 概念；产品线级失效（更细粒度能力按产品线拆） |
| D4 全局连坐 | `_revoked_products: {product_id: reason}` 按产品线隔离 |
| D5 离线永久绕过 | 72h 未成功校验 → 禁导出/允许试用；缓存 TTL 6h；接口地址只读配置不读环境变量 |
| D8 平台文案相反 | 后台作废页 / 确认框 / 文档统一为真实行为 + 明确边界 |

### 服务端接口

| 接口 | 用途 |
|---|---|
| `GET /api/revoked[?codes=A,B]` | 返回作废名单 `{ok, revoked:[{code,reason}], count}`，`Cache-Control: no-store` |
| `POST /api/revoked_ack` | 客户端命中并拦截后的回执（写 `blocks` 表，后台 /manage 可见） |
| `GET /health` / `GET /summary` / `POST /api/report` | 原有健康检查 / 转卖线索 / 激活上报 |

> 后台换绑/改台数走 `POST /reissue`：生成新码（沿用客户信息），旧码追加 `superseded` 事件 →
> 自动进入作废名单，联网客户端会停用旧码。详见 `docs/DEPLOY.md` §4 端到端验证。
