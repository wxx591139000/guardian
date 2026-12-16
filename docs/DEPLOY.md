# guardian 服务端部署指南（朋友 / 自己的服务器）

> 适用：任何 Linux VPS（Python ≥ 3.10，纯标准库，无需 pip install）。
> 目标：**零影响**——不抢已有服务的端口/目录/systemd；出问题不影响机器上其它项目。
> 两个服务：`license_server`（端口 3010，给客户端用）与 `admin_server`（端口 3011，给你自己手机发码用）。

---

## 0. 先定 5 件事

| 项 | 建议 | 注意 |
|---|---|---|
| 项目名/目录 | `/opt/<项目名>/` | 每个产品独立目录 |
| 端口 | 上报/吊销 `3010`，发码后台 `3011` | **同一台 VPS 上已有服务占用了就换**（如 3020/3021），先 `ss -tlnp` 确认 |
| 域名 | `license.<你的域名>` / `admin.<你的域名>` | 必须 HTTPS；也可只用一个域名不同路径 |
| 密钥 | `.xxx_secret`（每个产品独立） | **丢了所有已发码无法重发**，务必离线备份 |
| 管理口令 | 自动生成的 `.admin_token` | 600 权限，勿提交 git |

> 客户端配置里的 `report_endpoint` 写 `https://license.<域名>/api/report`，
> 吊销接口会自动推导为同域名的 `/api/revoked`，**不需要单独再配一个域名**。

---

## 1. 准备服务器

```bash
# 0) 确认端口空闲（★ 不抢现有服务）
ss -tlnp | grep -E ':3010|:3011'      # 应无输出（或改用别的端口）

# 1) 建目录（用普通用户拥有，不用 root 跑服务）
sudo mkdir -p /opt/myapp/data
sudo chown -R "$USER" /opt/myapp

# 2) 把 guardian 库 + 你的项目配置 + 密钥传上去
#    本地目录结构示例：~/guardian/guardian/  +  ~/myapp/myapp_config.py + ~/myapp/.myapp_secret
scp -r guardian/ myapp_config.py .myapp_secret user@server:/opt/myapp/
```

> 安装方式二选一：
> - **拷贝 `guardian/` 目录**（推荐，自包含；`python -m guardian.server.license_server` 在 `/opt/myapp` 下即可运行）
> - 或 `pip install -e ~/guardian`（若服务器允许装包）

---

## 2. systemd 服务

`templates/` 里有模板，替换 `<项目名>`、路径、端口后放到 `/etc/systemd/system/`。

### license_server（3010：上报 + 台数 + 作废名单 + 拦截回执）

```ini
[Unit]
Description=myapp license server
After=network.target

[Service]
Type=simple
User=www-data
WorkingDirectory=/opt/myapp
Environment=GUARDIAN_DB=/opt/myapp/data/license.db
Environment=GUARDIAN_LEDGER=/opt/myapp/data/licenses.jsonl
ExecStart=/usr/bin/python3 -m guardian.server.license_server \
    --port 3010 --bind 127.0.0.1 \
    --db /opt/myapp/data/license.db --ledger /opt/myapp/data/licenses.jsonl
Restart=always
RestartSec=5
MemoryMax=128M
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
```

### admin_server（3011：发码后台，只给自己用）

```ini
[Unit]
Description=myapp license admin
After=network.target

[Service]
Type=simple
User=www-data
WorkingDirectory=/opt/myapp
Environment=GUARDIAN_DB=/opt/myapp/data/license.db
Environment=GUARDIAN_LEDGER=/opt/myapp/data/licenses.jsonl
ExecStart=/usr/bin/python3 -m guardian.server.admin_server \
    --port 3011 --bind 127.0.0.1 \
    --config myapp_config \
    --ledger /opt/myapp/data/licenses.jsonl \
    --db /opt/myapp/data/license.db \
    --token-file /opt/myapp/data/.admin_token
Restart=always
RestartSec=5
MemoryMax=128M
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now myapp-license myapp-admin
sudo systemctl status myapp-license myapp-admin --no-pager
```

> 首次启动 `admin_server` 会自动生成管理口令并打印在日志里：`journalctl -u myapp-admin | grep 口令`
> 也可直接看文件：`sudo cat /opt/myapp/data/.admin_token`

**关键**：`license_server` 与 `admin_server` 必须共用同一个 `--ledger` 和同一个 `--db`，
否则「后台作废了，客户端拉不到」。

---

## 3. 对外暴露（只反代，不给公网直连端口）

两个服务都只监听 `127.0.0.1`。选一种：

### 方案 A：Nginx + Let's Encrypt（最常见）

```nginx
# /etc/nginx/sites-available/myapp-license
server {
    listen 443 ssl;
    server_name license.example.com;
    ssl_certificate     /etc/letsencrypt/live/license.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/license.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:3010;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
}

server {
    listen 443 ssl;
    server_name admin.example.com;
    ssl_certificate     /etc/letsencrypt/live/admin.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/admin.example.com/privkey.pem;

    # 发码后台建议再收一层：只允许你的常用 IP / 或加 Basic Auth
    # allow 1.2.3.4; deny all;
    location / {
        proxy_pass http://127.0.0.1:3011;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
}
```

### 方案 B：Cloudflare 隧道

```yaml
# ~/.cloudflared/config.yml（★ 改前先 cp 备份）
ingress:
  - hostname: license.example.com
    service: http://127.0.0.1:3010
  - hostname: admin.example.com
    service: http://127.0.0.1:3011
  - service: http_status:404
```

> 注意：Cloudflare 对 `/api/revoked` 这类 JSON 接口默认透传；响应头已带 `Cache-Control: no-store`，
> 不会被 CDN 缓存。若开了 WAF 机器人拦截，请确认客户端 UA（`guardian-client/1.1`）不被挡。

---

## 4. 部署后验证（逐项跑，不跳）

```bash
# ① 本地健康检查
curl -s http://127.0.0.1:3010/health          # {"ok": true}
curl -s http://127.0.0.1:3011/health          # {"ok": true}

# ② 作废名单接口（空也应是 ok:true + 空数组）
curl -s http://127.0.0.1:3010/api/revoked
# {"ok": true, "revoked": [], "count": 0}

# ③ 公网（走域名/HTTPS）
curl -s https://license.example.com/health
curl -s https://license.example.com/api/revoked

# ④ 密钥指纹一致（本机 与 服务器 必须一致，否则服务端发的码客户端不认）
cd /opt/myapp && python3 -c "
from guardian.core import crypto
print(crypto.secret_fingerprint(crypto.load_secret('.myapp_secret') or b''))"

# ⑤ 发一枚测试码（命令行或登录 admin.example.com 发码页）
python3 -m guardian.tools.issue --help
python3 -m guardian.tools.issue gen --product 1 --tier 100 --customer 测试 --config myapp_config
# 然后 clients 端粘码激活 → 后台 /customers 应看到「已激活 1/1 台」

# ⑥ 验证「作废真拦截」端到端
#    a. 后台 /manage 点作废
#    b. 客户端点导出（或等 5 分钟）→ 应被拒绝/弹提示
#    c. 后台 /manage 应出现「拦截回执（来自客户端）」
```

---

## 5. 备份与升级

**必须备份的 4 个东西（丢了任何一个都会出事）**

| 文件 | 丢了会怎样 |
|---|---|
| `.xxx_secret` | 所有已发的码无法再生成/校验/换发 → **最高优先级**，U 盘 + 网盘 + 密码管理器三处 |
| `data/licenses.jsonl` | 客户台账、作废状态全丢（作废名单依赖它） |
| `data/license.db` | 激活设备统计/拦截回执丢失（客户端可重新上报，但历史没了） |
| `data/.admin_token` | 只是管理口令，重生成即可 |

```bash
# 每日备份示例（crontab）
tar czf /backup/myapp-$(date +%F).tar.gz /opt/myapp/data /opt/myapp/.myapp_secret
```

**升级 guardian 库**：备份 `data/` 与密钥 → 替换 `/opt/myapp/guardian/` → `sudo systemctl restart myapp-license myapp-admin` → 重跑 §4 的 ①②③。
码型与台账格式向后兼容（旧码永远有效）。

---

## 6. 安全清单

- [ ] 两个服务只监听 `127.0.0.1`，公网只经 HTTPS 反代
- [ ] `.xxx_secret` 不进 git、不进部署包、权限 600
- [ ] `data/.admin_token` 权限 600；后台口令足够长（自动生成 24 字符）
- [ ] 发码后台额外限制来源 IP / Basic Auth（它是管理入口）
- [ ] `licenses.jsonl` 含客户昵称/联系方式（PII），备份同样要保护
- [ ] 确认 `license_server` 与 `admin_server` 指向同一份 ledger/db（否则作废不生效）
- [ ] 用一台测试机验证过「作废 → 客户端被拒 → 后台出现拦截回执」
