# 给 AI 的接入说明（INTEGRATION-FOR-AI）

> **这份文档是写给 AI 助手看的。** 人类读者请先看 `README.md`。
>
> 你的任务：把 `guardian` 通用授权防护体系接入一个**已有项目**，让它具备
> 授权码、设备绑定、台数限制、防盗追溯能力。
>
> 读完本文你应当能**独立完成接入并自证正确**，不需要问用户技术问题
> （需要用户决策的地方已明确标出 `❓需要用户决定`）。

---

## 0. 先判断：这个项目需要接入吗？

**需要**，如果满足以下全部：

- [ ] 是**离线运行**的桌面/CLI 工具（不依赖联网即可工作）
- [ ] 要**卖给别人**（需要控制谁能用）
- [ ] 可能被转卖/白嫖（需要一些防护）

**不需要**，如果：

- 是内部工具（没人会转卖）
- 是纯 SaaS（服务端本来就能控权限）
- 是开源免费项目（无授权概念）

→ 不需要的话，**直接告诉用户"这个项目不需要 guardian"**，别强行接入。

---

## 1. 30 秒了解 guardian 是什么

```
一个纯标准库 Python 包（零第三方依赖），提供：

  授权码       HMAC 签名，伪造不了
  设备绑定     4 项取 2 容错（换硬盘/重装系统不失效）
  台数限制     服务端统计，第 N+1 台拒绝
  联网作废     作废名单下发：激活时拒绝、导出门禁即时校验、5 分钟周期校验（v1.1.0）
  追溯         水印 + 激活上报 + 发码台账 + 拦截回执
  发码后台     手机浏览器可用（发码/查客户/作废/换绑加台数/转卖追踪）
```

**它不含任何业务逻辑** —— 档位、产品线、试用策略全部由配置文件定义。

> ⚡ **最快接入方式**：`python -m guardian.tools.issue new --dir <项目目录> --name "项目名" --prefix XXXX`
> 会生成 `<项目>_config.py` + 独立密钥 + `guardian/` 库拷贝 + `example_guard.py` + `.gitignore`，
> 然后改配置即可（见 §3 步骤 2）。其余步骤用于理解/排障。

---

## 2. 决策树：接入前先问用户这几件事

**按顺序问，一次问完，不要逐个挤牙膏：**

```
① 「你的产品打算怎么划分售卖单元？」
   → 一条产品线 = 一个可单独卖的东西
   → 例：基础版/专业版（同一产品两条档位）
        或 视频号版/公众号版（两条产品线，互斥）

② 「每个产品的档位怎么定？用数字代表什么？」
   → 这个数字会写进授权码，发出后永不能改
   → 例：500/1000/2000/20000（条数）
        或 30/365/3650（天数）
        或 1/3/5（座位数）

③ 「客户买几个设备？」
   → 默认限 1 台？还是按台数卖？

④ 「未授权时允许客户做什么？」
   → 完全不给用 / 可试用不可导出 / 全放开只限高级功能

⑤ 「有没有 VPS 可以部署服务端？」
   → 有 → 上报 + 台数限制 + 手机发码全开
   → 没有 → 只能本地授权（无台数限制、无追溯）
```

**把答案整理成配置文件，然后进入第 3 步。**

---

## 3. 接入步骤（严格按序，每步可验证）

### 步骤 1：拷贝代码

```bash
# ⚡ 推荐：自动生成项目骨架（库 + 配置 + 密钥 + 示例）
python -m guardian.tools.issue new --dir <你的项目> --name "你的应用名" --prefix XXXX
# 之后直接改 <项目>_config.py，跳到「步骤 3 验证密钥」之后

# 方式 A：手工拷目录（最简单）
cp -r ~/guardian/guardian/ <你的项目>/

# 方式 B：pip 安装
cd ~/guardian && pip install -e .
```

**验证**：
```bash
python -c "from guardian import Config, Product, Tier; print('ok')"
```
✅ 输出 `ok` 才能继续。

---

### 步骤 2：写配置文件

在项目根建 `<项目名>_config.py`（**必须这个名字**，CLI 才能自动找到）：

```python
from guardian.config import (
    Config, Product, Tier, DevicePolicy, RevocationPolicy, UnlicensedPolicy
)

CFG = Config(
    # ---------- 身份（★ 发出过码后永不改）----------
    app_name="你的应用名",
    code_prefix="XXXX",            # 4-8 个大写字母，全局唯一
    secret_file=".xxxx_secret",

    # ---------- 业务（来自第 2 步的用户回答）----------
    products=[
        Product(id=1, name="基础版",
                tiers=[Tier(value=500,  name="轻量"),
                       Tier(value=2000, name="专业")]),
    ],

    # ---------- 策略 ----------
    device_policy=DevicePolicy(
        default_max_devices=1,     # 发码默认台数
        offline_grace_days=7,      # 断网策略（见下表）
    ),
    unlicensed=UnlicensedPolicy(
        capture_limit=50,          # 0=不限，>0=最多能处理多少
        allow_download=False,
    ),

    # ---------- 服务端（无 VPS 就留空）----------
    report_endpoint="",            # 有 VPS 时填 https://license.xxx.com/api/report
    # 填了 report_endpoint 后联网作废自动生效（吊销接口自动推导为 /api/revoked）：
    revocation=RevocationPolicy(), # 默认：周期 300s / 导出前 60s 内复用 / 离线宽限 72h
)
```

#### 断网策略怎么选（`offline_grace_days`）

| 值 | 含义 | 适合 |
|---|---|---|
| `None` | 断网一律放行 | 不想因网络问题被投诉 |
| `0` | 断网拒绝激活 | 防盗优先，但客户网络差会骂 |
| `N`（推荐 7） | 断网可用 N 天 | 折中 |

#### `code_prefix` 怎么选

- 4-8 个大写字母，**不要用 `SPHDL`**（已被占用）
- 建议取项目名缩写，如 `XHSDL`、`PDFX`
- ⚠️ 发出第一个码之后就**永远不能改**

**验证**：
```bash
python -c "
from xxxx_config import CFG
print('产品:', [(p.id, p.name, [t.value for t in p.tiers]) for p in CFG.products])
print('未授权额度:', CFG.unlicensed.capture_limit)
"
```
✅ 输出与用户需求一致。

---

### 步骤 3：生成密钥

```bash
cd ~/guardian
python -m guardian.tools.issue init-key --secret <你的项目>/.xxxx_secret
```

**验证**：
- 打印出「密钥指纹」（8 位 hex）
- `<项目>/.xxxx_secret` 文件存在，内容 64 位 hex

**⚠️ 必须提醒用户**：立即备份这个文件到 U 盘 + 网盘 + 密码管理器。
丢失后所有已发出的码都无法再生成或更换。

---

### 步骤 4：客户端接入

找到项目里的**授权相关代码**（可能有旧的实现），替换为 guardian：

```python
from guardian.client import Guard

class YourApp:
    def __init__(self):
        # ★ 第一件事：构造 Guard（内部会后台预热设备指纹，不阻塞）
        self.guard = Guard(CFG, log_fn=self.push_log)

        # ★ 配置异常必须告知用户（不能静默）
        if self.guard.startup_warning:
            self.push_log("warn", self.guard.startup_warning)
            # GUI: root.after(600, lambda: messagebox.showwarning(...))
            # CLI: print 到 stderr

    # ---- 受保护的动作 ----
    def on_export(self):
        ok, msg = self.guard.check_action(PRODUCT_ID, "download")
        if not ok:
            self.show_activate_dialog(msg)
            return
        self.do_export()

    # ---- 激活 ----
    def show_activate_dialog(self, hint=""):
        # ★ 显示本机设备信息（客户发给你才能发绑定码）
        #   必须传 wait：构造后指纹还在后台采集，立即取会是空的
        di = self.guard.device_info(wait=5)
        if di["ready"]:
            print("设备码:", di["display"])
            print("绑定串:", di["token"])    # ← 客户要发这个给你
        code = input("粘贴授权码: ").strip()
        ok, msg = self.guard.activate(code)
        print(msg)
```

#### 关键 API 速查

| API | 用途 | 返回 |
|---|---|---|
| `Guard(CFG, log_fn=)` | 构造（读配置、恢复授权、预热指纹） | Guard |
| `.activate(code)` | 激活授权码 | `(ok: bool, msg: str)` |
| `.is_licensed(pid)` | 某产品线是否已授权 | bool |
| `.label(pid)` | 档位展示名（如「标准（500）」） | str |
| `.check_action(pid, action)` | 门禁检查 | `(ok, msg)` |
| `.unlicensed_capture_limit(pid)` | 未授权时能处理多少（0=不限） | int |
| `.device_info()` | 本机设备码/绑定串（**非阻塞**，可能 ready=False） | dict |
| `.device_info(wait=5)` | ★ **授权弹窗必须用这个**（等指纹就绪） | dict |
| `.deactivate(pid=None)` | 清除授权 | bool |
| `.check_revocations()` | 立即拉一次作废名单（启用服务端时有效） | `{product_id: reason}` |
| `.is_revoked(pid)` / `.revoked_reason(pid)` | 该产品线是否因作废被停用 | bool / str |
| `.stop_revoke_watch()` | 退出前停掉后台周期校验线程 | None |
| `.startup_warning` | 配置异常提示（非空→必须显示） | str |

#### 四个必做

1. **`startup_warning` 非空必须显示给用户**（否则客户以为"码废了"）
2. **门禁放在"唯一出口"**：如导出/下载函数的最开头，不要放在每个按钮里
3. **`Guard` 只能构造一次**（构造函数会读文件 + 启动线程）
4. ★ **显示设备码时必须 `device_info(wait=5)`**
   —— 构造后指纹在后台采集（约 1.8 秒），立即取返回 `ready=False` + 空字符串。
   不传 wait 会让客户看到"设备码是空白"，以为功能坏了。
   （这是 2026-10-20 实测发现的接入陷阱）

**验证（关键）**：
```bash
# 1) 无授权时门禁生效
python -c "
from xxxx_config import CFG
from guardian.client import Guard
g = Guard(CFG)
print('未授权:', g.is_licensed(1))                    # 应 False
print('导出门禁:', g.check_action(1, 'download')[0])   # 应 False
"

# 2) 发个测试码，激活
cd ~/guardian
python -m guardian.tools.issue gen --product 1 --tier 500 --customer "测试"
# 复制打印出的码

python -c "
from xxxx_config import CFG
from guardian.client import Guard
g = Guard(CFG)
print(g.activate('<粘贴码>'))     # 应 (True, '激活成功...')
print('已授权:', g.is_licensed(1))  # 应 True
"
```

---

### 步骤 5（可选）：部署服务端

**只在用户有 VPS 且需要「台数限制 / 转卖追溯」时做。**

```bash
# 0) 先确认端口空闲（★ 不能抢现有服务）
ss -tlnp | grep -E ':3010|:3011'   # 应无输出

# 1) 建目录
sudo mkdir -p /opt/<项目>/data
sudo chown -R $USER /opt/<项目>

# 2) 传代码 + 配置 + 密钥
scp -r guardian/ <项目>_config.py .xxxx_secret root@vps:/opt/<项目>/

# 3) 上报服务 (3010)
sudo cp ~/guardian/templates/myapp-license.service /etc/systemd/system/<项目>-license.service
# 改里面的 WorkingDirectory / 端口 / 路径
sudo systemctl enable --now <项目>-license

# 4) 发码后台 (3011)
sudo cp ~/guardian/templates/myapp-admin.service /etc/systemd/system/<项目>-admin.service
sudo systemctl enable --now <项目>-admin

# 5) 健康检查
curl -s localhost:3010/health    # {"ok": true}
curl -s -o /dev/null -w "%{http_code}" localhost:3011/   # 200

# 6) 配 Cloudflare 隧道（★ 先备份）
sudo cp /root/.cloudflared/config.yml /root/.cloudflared/config.yml.bak-$(date +%Y%m%d)
# 加 ingress: license.xxx.com→3010, admin.xxx.com→3011
sudo systemctl reload cloudflared

# 7) 核对密钥指纹（★ 必做，否则"服务端发的码客户端不认"）
python -c "
from guardian.core import crypto
print(crypto.secret_fingerprint(crypto.load_secret('.xxxx_secret') or b''))
"
# VPS 上跑同样命令，两个指纹必须一致
```

**验证**：
```bash
# 从本机测公网
curl -s https://license.xxx.com/health          # {"ok":true}
# 旧口令/新口令各测一次登录（303=成功，200=被拒）
```

---

### 步骤 6：客户端指向服务端

在配置文件里填 `report_endpoint`，重新跑一遍步骤 4 的验证。

**验证「台数限制」真的生效**：
```bash
# 用同一个限 1 台的码，模拟两台设备上报
python -c "
from guardian.server import license_server as LS
LS.db_init('/tmp/t.db')
print(LS.record('码A','设备1','1.0','1.1.1.1',max_devices=1,db='/tmp/t.db'))  # allowed=True
print(LS.record('码A','设备2','1.0','1.1.1.2',max_devices=1,db='/tmp/t.db'))  # allowed=False
"
```

---

## 4. 自检清单（接入完成必须全部通过）

**逐项跑，不要跳。任何一项失败都不能算完成。**

```
□ 1. 模块可导入
     python -c "from guardian import Config; print('ok')"

□ 2. 配置文件正确
     python -c "from xxxx_config import CFG; print([p.name for p in CFG.products])"

□ 3. 密钥存在且能读
     python -c "from guardian.core import crypto; from xxxx_config import CFG; \
       print(bool(crypto.load_secret(CFG.secret_file)))"    # 应 True

□ 4. 能发码
     python -m guardian.tools.issue gen --product <PID> --tier <T>

□ 5. 能校验自己发的码
     python -m guardian.tools.issue verify <上面的码>

□ 6. 未授权时门禁生效
     python -c "from xxxx_config import CFG; from guardian.client import Guard; \
       g=Guard(CFG); print(g.check_action(<PID>,'download')[0])"    # 应 False

□ 7. 激活后门禁放行
     （用第 4 步的码跑 activate，再查 check_action）              # 应 True

□ 8. 配置损坏能恢复
     ① 激活后确认 config.json.bak 存在
     ② 把 config.json 写坏
     ③ 重新构造 Guard → is_licensed 应仍为 True

□ 9. 密钥不在版本控制里
     git status --short | grep -E "secret|_key.py"    # 应无输出
     cat .gitignore | grep -E "secret|_key"           # 应有

□ 10.（有服务端时）公网健康检查 200
      curl -s https://license.xxx.com/health

□ 11.（有服务端时）作废名单接口可访问
      curl -s https://license.xxx.com/api/revoked   # 应 {"ok": true, "revoked": [...], ...}

□ 12.（有服务端时）作废链路端到端：后台作废一枚测试码 → 客户端 check_action 被拒
      （且后台 /manage 出现「拦截回执」）

□ 13. 没有服务端时作废不生效（行为同 v1.0.0）
      —— 确认 report_endpoint 为空时 Guard 不会因「从未联网校验」拒绝导出
```

---

## 5. 常见错误（AI 最容易犯的）

| 错误 | 后果 | 正确做法 |
|---|---|---|
| ❌ 改 guardian 源码去适配项目 | 升级时会冲突，且引入 bug | **只写配置文件**，不改库 |
| ❌ 把密钥写进代码或提交 git | 谁都能造码 | 密钥文件 + `.gitignore` |
| ❌ `code_prefix` 抄别的项目 | 两个项目的码互认 | 每个项目独立前缀 |
| ❌ 门禁放在每个按钮里 | 总有路径绕过 | 放在**唯一出口函数**开头 |
| ❌ 忽略 `startup_warning` | 客户以为"码废了" | 必须显示给用户 |
| ❌ 构造多个 Guard 实例 | 重复读文件/起线程 | 全局构造一次 |
| ❌ 改已发出的档位 `value` | 老客户码降级/失效 | value 永不改，只改 `name` |
| ❌ 服务端/客户端密钥不同 | 服务端发的码客户端不认 | 核对 `secret_fingerprint` |
| ❌ 不测断网场景 | 客户网络差时激活失败 | 明确配 `offline_grace_days` |
| ❌ 上报/回执失败时阻断用户 | 差评 | 上报/回执必须静默（guardian 已内置） |
| ❌ 服务端没给 `license_server` 传 `--ledger`（或 admin 与 license 用了两份 ledger） | 后台作废了但客户端拉不到，作废等于没做 | 两个服务指向**同一份** `licenses.jsonl`（见 `docs/DEPLOY.md`） |
| ❌ 用 `report_endpoint` 填的域名下 `/api/revoked` 被 CDN 缓存 | 作废后迟迟不生效 | 确认响应头 `Cache-Control: no-store`，WAF 不拦 `guardian-client/*` |

---

## 6. 需要向用户确认的红线（不要自己决定）

| 红线 | 为什么必须用户定 |
|---|---|
| **code_prefix** | 发出第一个码后永不能改 |
| **档位 value** | 同上（改了已售码会失效或降级） |
| **默认台数** | 影响客户体验与转卖风险 |
| **断网策略** | 严了被骂，松了被绕 |
| **未授权能做什么** | 商业模式决策 |
| **密钥备份** | 用户自己保管，AI 不能代管 |

---

## 7. 接完之后做什么

```
□ 告诉用户：密钥指纹（8 位 hex）+ 备份提醒
□ 告诉用户：怎么发码（CLI 还是后台）
□ 告诉用户：客户怎么看自己的设备码（用于发绑定码）
□ 把这个项目的 code_prefix / 密钥位置记进项目的 README
□ 如果部署了服务端：记下端口 / 域名 / systemd 服务名
```

---

## 8. 参考文档索引

| 想了解 | 看这里 |
|---|---|
| 部署服务端到自己的服务器 | `docs/DEPLOY.md` |
| 联网作废的机制与边界 | `README.md`「联网作废的边界」+ `docs/DEPLOY.md` §4 |
| 完整能力清单 | `docs/SPEC.md` |
| 架构与设计理由 | `docs/ARCHITECTURE.md` |
| 已知的坑（27 条） | `docs/PITFALLS.md` |
| 测试怎么写 | `docs/TEST_PLAN.md` |
| 人类向的接入指南 | `README.md` |
| 项目状态与缺陷修复史 | `STATUS.md` |

---

## 9. 一个最小可运行示例

照抄改改就能跑：

```python
# demo_config.py
from guardian.config import Config, Product, Tier, DevicePolicy, UnlicensedPolicy
CFG = Config(
    app_name="DemoTool", code_prefix="DEMOT",
    secret_file=".demot_secret",
    products=[Product(id=1, name="标准版",
                      tiers=[Tier(100, "基础"), Tier(500, "专业")])],
    device_policy=DevicePolicy(default_max_devices=1, offline_grace_days=7),
    unlicensed=UnlicensedPolicy(capture_limit=20, allow_download=False),
)
```

```python
# demo.py
from guardian.client import Guard
from demo_config import CFG

g = Guard(CFG, log_fn=lambda lv, t: print(f"[{lv}] {t}"))
if g.startup_warning:
    print("⚠", g.startup_warning)

print("已授权:", g.is_licensed(1))

if not g.is_licensed(1):
    di = g.device_info()
    print("你的设备码:", di["display"], "绑定串:", di["token"])
    code = input("粘贴授权码: ").strip()
    print(g.activate(code))

ok, msg = g.check_action(1, "download")
print("能否导出:", ok, msg)
```

```bash
cd ~/guardian
python -m guardian.tools.issue init-key --secret ../demo/.demot_secret
python -m guardian.tools.issue gen --product 1 --tier 500 --customer 测试
# 把码粘给 demo.py
```

---

## 附录：本文档的验证状态

**本文档的每个步骤都实测跑过**（2026-10-20），不是凭记忆写的：

| 步骤 | 验证方式 | 结果 |
|---|---|---|
| 步骤1 拷贝代码 | 拷到 `/tmp/ai_integration` 独立目录 | ✅ 可导入 |
| 步骤2 配置文件 | 写 `demot_config.py` 并读回 | ✅ |
| 步骤3 密钥 | 生成 + 导出 `_key.py` | ✅ 指纹 a9c7600b... |
| 步骤4 客户端接入 | 门禁/激活/设备码全跑 | ✅ |
| 步骤5 发码 | CLI 自动找到 `demot_config.py` | ✅ |
| 自检8 配置恢复 | 真实写坏 `config.json` | ✅ 从 `.bak` 恢复 |
| 自检9 密钥不入库 | 检查 `.gitignore` | ✅ |

**验证过程中发现并修复了 2 个接入缺陷**：
1. `device_info()` 预热未完成时返回空 → 加 `wait` 参数
2. CLI 只认 `guardian_config.py`，不认文档说的 `<项目>_config.py` → 改为自动扫描

**如果你按本文接入时发现某步走不通，说明文档有遗漏 —— 请报告，不要自己绕过去。**
