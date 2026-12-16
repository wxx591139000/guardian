# Changelog

本项目遵循语义化版本（SemVer）。版本单一事实源：`guardian/__init__.py` 的 `__version__`。

## [1.1.0] - 2026-12-16

### 新增
- **联网作废（吊销）真正拦截**
  - 客户端新增 `guardian/client/revocation.py`：
    - 激活时校验：作废码直接拒绝激活
    - 导出/下载前校验：`RevocationPolicy.action_max_age_seconds`（默认 60s）内复用结果，超时当场同步拉一次
    - 后台线程周期校验：`interval_seconds`（默认 300s），`auto_start=True` 时 Guard 构造自动启动
    - 按产品线隔离：`{product_id: reason}`，不连坐其它已购产品线
    - 档位真降：`Guard.info()` 对被作废产品线返回 `None`（`is_licensed()=False`、试用策略生效）
    - 离线策略：缓存 TTL 6h 内仍拦；超过 `offline_grace_hours`（默认 72h）未成功校验 → 禁导出/下载，允许试用；网络失败不凭空封号
    - 拦截回执：命中并拦下时异步 `POST /api/revoked_ack`（失败静默）
  - 服务端 `license_server`：
    - `GET /api/revoked[?codes=A,B]`，来源为台账事件流（取每码最后状态；`voided` / `superseded` 均视为失效），响应 `Cache-Control: no-store`
    - `POST /api/revoked_ack` + `blocks` 表 + `record_block()` / `blocks_of_code()`
    - 新增 `--ledger` 参数与 `GUARDIAN_LEDGER` 环境变量
  - 配置新增 `RevocationPolicy`（`endpoint` / `interval_seconds` / `action_max_age_seconds` / `offline_grace_hours` / `cache_ttl_seconds` / `timeout_seconds` / `auto_start`）
  - 接口地址只从 `Config` 推导/读取，**不读环境变量**（防劫持）
- **发码后台**
  - `/reissue`：换绑设备 / 改台数 / 重发新码（沿用客户信息；旧码追加 `superseded` 事件 → 自动进入作废名单失效）
  - 管理页新增「拦截回执（来自客户端）」卡片；查客户列表增加「已换发」标签
  - 作废/恢复页文案更正：与联网拦截真实行为一致，并明确三种拦不住的情况
- **接入脚手架**
  - `python -m guardian.tools.issue new --dir <目录> --name <名> --prefix <前缀>`
    （或 `python -m guardian.tools.scaffold ...`）：生成配置 + 独立密钥 + guardian 库拷贝 + 示例 + .gitignore
- **文档**
  - 新增 `HANDOFF-FOR-FRIEND-AI.md`（交给朋友 AI 的自包含交接文档：6 个必问问题、路线 A/B、配置契约、作废边界、红线、验收清单）
  - 新增 `docs/DEPLOY.md`（朋友/自有服务器部署 SOP：systemd、Nginx/CF、验证、备份、安全清单）
  - `templates/myapp-license.service` / `myapp-admin.service` 补充 `--ledger` / `--bind` / `--token-file`
  - 同步 README / INTEGRATION-FOR-AI / ARCHITECTURE / SPEC / PITFALLS / TEST_PLAN / PROGRESS / STATUS

### 修复
- 发码后台与 CLI：**不分档产品**不再生成 v1 老码（旧代码把 product 置 0，客户端会把 v1 码归到第一个产品线，产品不是第一个时会发错）。现在始终写入产品号。
- 清理 v1.0.0 文档中「作废只记账不拦截」的过时口径（只适用于未配置服务端的场景，已按实际情况区分说明）。

### 测试
- 新增 `tests/test_revocation.py`（38 项）；`tests/test_admin.py` 增加 10 项（作废文案 / 拦截回执 / 换发）
- 合计 **135/135** 全过（49 + 16 + 32 + 38）

## [1.0.0] - 2026-10-20

- 首个可用版本：授权码（v1–v4）、设备指纹（4 项取 2，跨平台）、台数限制、激活上报、
  发码后台（手机可用）、台账、配置自动备份恢复、发码 CLI、87 项测试。
- 详见 `docs/archive-20261020.md`。
