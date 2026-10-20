# 项目状态 — guardian v1.0.0

> 通用授权防护体系。从 sphdl（微信视频号下载器）真实商业验证中提炼。
> 建成日期：2026-10-20 ｜ 测试：**87/87 全过**

---

## 一、已完成

| 模块 | 文件 | 行数 | 状态 |
|---|---|---|---|
| 配置契约 | `guardian/config.py` | 250 | ✅ |
| 密钥/签名 | `guardian/core/crypto.py` | 195 | ✅ |
| 授权码 | `guardian/core/code.py` | 330 | ✅ |
| 设备指纹 | `guardian/core/device.py` | 355 | ✅ |
| 客户端门禁 | `guardian/client/guard.py` | 355 | ✅ |
| 配置持久化 | `guardian/client/store.py` | 175 | ✅ |
| 上报服务 | `guardian/server/license_server.py` | 265 | ✅ |
| 发码后台 | `guardian/server/admin_server.py` | 700 | ✅ |
| 发码 CLI | `guardian/tools/issue.py` | 355 | ✅ |
| 测试 | `tests/*.py` | 536 | ✅ 87/87 |

**合计 3516 行**（含测试）。

---

## 二、能力清单

### 授权码
- 四种码型并存（v1/v2/v3/v4），旧的永不删除
- HMAC-SHA256 签名，前缀按版本区分防跨版本互窜
- Crockford Base32 编码（去掉 I L O U，便于人工抄写）
- 视觉分组 `PREFIX-XXXX-XXXX-...`
- 支持档位 / 产品线 / 有效期 / 死绑设备 / 限台数

### 设备指纹
- 4 项分量（MachineGuid / 主板 UUID / CPU ID / 硬盘序列号）
- **4 项取 2** 容错匹配
- 跨平台：Windows（PowerShell CIM）/ Linux（/etc/machine-id + DMI）/ macOS（ioreg）
- 三层缓存（内存 / 磁盘 30 天 / 后台线程预热）
- 实测：首次采集 1839ms，缓存后 0ms

### 客户端门禁
- `activate()` 五步校验（格式→产品→绑定→台数→落盘）
- `check_action()` 未授权策略（可试用不可导出）
- `check_device_limit()` 台数校验（含断网策略）
- 配置自动 `.bak` + 三条损坏恢复路径
- `startup_warning` 供界面弹窗

### 服务端
- 上报存储（存哈希不存明文）
- 台数统计与超限判定（**超限也入库**）
- 转卖线索（一码多机 / 一机多码）
- 设备列表查询（供查客户页）

### 发码后台（手机可用）
- `/` 发码（产品/档位联动，台数默认值可配）
- `/customers` 查客户（**显示实际激活设备与版本**）
- `/suspect` 转卖追踪
- `/manage` 改档/改名/作废/恢复
- 全站登录，口令 600 权限

### 发码 CLI
- `init-key` / `export-key` / `gen` / `verify` / `ledger`
- 台账 append-only 事件流（改名/作废不覆盖原记录）

---

## 三、测试覆盖

| 测试 | 项数 | 覆盖 |
|---|---|---|
| `test_integration.py` | **49** | 配置校验 / 密钥 / 四种码型 / 篡改拒绝 / **无密钥造不出码** / 设备绑定 / 配置备份恢复 / 未授权门禁 / 产品互斥 / 重启持久化 |
| `test_server.py` | **16** | 记录与台数 / 重复上报去重 / 不限台数 / 转卖线索 / 设备查询 / HTTP 接口 |
| `test_admin.py` | **22** | 登录 / 发码 / **查客户显示设备与版本** / 超限告警 / 改名 / 作废恢复 / 转卖追踪 |

**关键验证项**：
- G4：删掉 `_key.py` 后，真码也校验失败 + 无法生成码（子进程验证）
- G8/G9：配置文件损坏/被删 → 从 `.bak` 恢复授权
- A3c：查客户页显示「已激活 1/1 台」+ 设备码 + 版本
- A4a：超限显示「已激活 2/1 台」

---

## 四、修复的真实缺陷（开发过程中暴露）

| 缺陷 | 现象 | 修法 |
|---|---|---|
| **档位表非幂等** | 两次 `init_tier_table` 导致编码错位，500 被解析成 2000 | 改为幂等：首次按数值升序固化，后续只追加 |
| **v1 老码无法激活** | v1 码无产品线字段（product=0），被判定"未知产品线" | 自动归属第一个产品（已售码永远有效） |
| **不分档产品显示"未知档位(0)"** | 附加模块类产品显示错误 | `label_of()` 对不分档产品直接返回产品名 |
| **默认密钥名不读配置** | 配了 `.demo_secret` 却找 `.myapp_secret` | CLI 默认从 `cfg.secret_file` 读 |

---

## 五、待补（不影响使用）

| 项 | 说明 | 优先级 |
|---|---|---|
| 客户排查文档模板 | 三份 docx 的生成脚本（sphdl 已有，可移植） | 中 |
| 码型 v5+ 扩展指南 | 当前四种够用，写清怎么加 | 低 |
| 微信/支付宝收款对接 | 现在是手动填价格 | 低 |
| 换绑次数限制 | 行业惯例 1~3 次/年 | 中 |
| 到期自动降级 | `days` 字段已支持，UI 未做 | 中 |

---

## 六、怎么给新项目用

```bash
# 1) 拷贝 guardian/ 到新项目（或 pip install -e ~/guardian）
# 2) 照着 templates/config_example.py 写配置
# 3) python -m guardian.tools.issue init-key --secret .xxx_secret
# 4) 客户端：from guardian.client import Guard
# 5) 部署 server/ 两个服务到 VPS
```

完整接入清单见 `README.md`。

---

## 七、和 sphdl 的关系

| | sphdl | guardian |
|---|---|---|
| 定位 | 具体产品 | 通用组件库 |
| 授权体系 | 内嵌在 `sphdl/license.py` 等 | 抽出为独立包 |
| 业务耦合 | 视频号/公众号、档位语义 | 全部配置化 |
| 代码量 | 3000+ 行（含业务） | 3516 行（纯防护 + 测试） |

**guardian 是 sphdl 防护能力的通用化重写**，不是简单拷贝：
- 去掉所有业务耦合（视频号/公众号/条数）
- 修复了开发中发现的 4 个真实缺陷
- 补齐了 sphdl 没有的能力（Linux/macOS 指纹、幂等档位表、配置校验）

sphdl 继续用自己那套（已商业验证，不动）；
guardian 给**以后的新产品**用。
