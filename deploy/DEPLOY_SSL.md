# 云服务器生产级部署与 HTTPS (SSL) 配置指南

> 适用架构：**2 核 2G 云服务器 + 方案 B（宿主机 Nginx 统一接管 80/443 + Let's Encrypt 自动 SSL + Docker 监听 `127.0.0.1:8088`）**
> 目标域名：`https://apitest.gendaogg.xyz`

---

## 部署前 2 项检查

1. **云厂商安全组 / 防火墙**：入站规则放行 TCP `80` 和 `443`（无需放行 `8088` 或 `8000`）。
2. **域名 DNS 解析**：确认 `apitest.gendaogg.xyz` 的 `A` 记录已指向当前云服务器公网 IP，可在本地验证：
   ```bash
   ping -c 2 apitest.gendaogg.xyz
   ```
   *(注：中国大陆地域云服务器需确保域名已完成 ICP 备案，香港/海外节点免备案。)*

---

## 第 1 步：为 2 核 2G 服务器开启 2G Swap（强烈推荐，防构建 OOM）

先检查是否已有 Swap：
```bash
free -h
```
如果 `Swap` 为 `0B`，执行以下命令一次性开启 2G 虚拟内存：
```bash
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
free -h
```

---

## 第 2 步：拉取代码并配置生产 `.env`

```bash
git clone https://github.com/Gendaogg/ai-api-test-platform.git
cd ai-api-test-platform
cp .env.example .env
```

先用 Python 生成两串高强度随机密钥（分别用于 `JWT_SECRET_KEY` 和 `WEBHOOK_TOKEN`）：
```bash
python3 -c "import secrets; print('JWT_SECRET_KEY=' + secrets.token_urlsafe(40)); print('WEBHOOK_TOKEN=' + secrets.token_urlsafe(32))"
```

编辑 `.env`（`nano .env` 或 `vim .env`），核心生产配置参考如下：
```dotenv
# 1. 数据库（2核2G 推荐默认轻量 SQLite 持久化到 ./data/test_platform.db）
DATABASE_URL=sqlite:///./data/test_platform.db

# 2. 大模型配置（替换为你的真实 API Key）
LLM_API_KEY=sk-你的真实Key
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_MODEL=qwen-plus
LLM_AVAILABLE_MODELS=qwen-plus,qwen-max,qwen-turbo,deepseek-chat,deepseek-v3

# 3. 宿主机 Nginx 反代模式（仅监听本机回环 127.0.0.1:8088，不直接暴露公网）
WEB_BIND_HOST=127.0.0.1
WEB_PORT=8088
CORS_ORIGINS=https://apitest.gendaogg.xyz

# 4. 生产级安全治理（公网部署强烈建议开启全站 JWT 鉴权 + 访客演示 + AI 限流）
WEBHOOK_TOKEN=替换成上面生成的随机串
AUTH_ENABLED=true
AUTH_GUEST_DEMO_ENABLED=true
JWT_SECRET_KEY=替换成上面生成的随机串
JWT_EXPIRE_MINUTES=720
AI_RATE_LIMIT_PER_MINUTE=30
GUEST_AI_RATE_LIMIT_PER_MINUTE=5

# 5. SSRF 防护（拦截云元数据与未授权内网探测，白名单放行内置靶场 127.0.0.1）
SSRF_BLOCK_CLOUD_METADATA=true
SSRF_BLOCK_PRIVATE_IPS=true
SSRF_ALLOWED_HOSTS=127.0.0.1,localhost
SCHEDULER_ENABLED=true
```

---

## 第 3 步：启动 Docker 容器并验证本地回环

```bash
docker compose up -d --build
```

查看容器状态并验证本机 `127.0.0.1:8088` 正常响应：
```bash
docker compose ps
curl -i http://127.0.0.1:8088/health
# 期望返回 HTTP/1.1 200 OK 以及 {"status":"ok"}
```

*(可选：后续若需使用 Alembic 手动管理表结构升级，可直接执行 `docker compose exec backend alembic upgrade head`。)*

---

## 第 4 步：安装宿主机 Nginx 并启用 HTTP 反向代理

### Ubuntu / Debian 系统：
```bash
sudo apt update
sudo apt install -y nginx certbot python3-certbot-nginx

sudo cp deploy/nginx-host-http.conf /etc/nginx/sites-available/apitest.gendaogg.xyz
sudo ln -sf /etc/nginx/sites-available/apitest.gendaogg.xyz /etc/nginx/sites-enabled/apitest.gendaogg.xyz
sudo nginx -t && sudo systemctl reload nginx
```

### CentOS / Alibaba Cloud Linux / Rocky 系统：
```bash
sudo dnf install -y nginx certbot python3-certbot-nginx
sudo systemctl enable --now nginx

sudo cp deploy/nginx-host-http.conf /etc/nginx/conf.d/apitest.gendaogg.xyz.conf
sudo nginx -t && sudo systemctl reload nginx
```

先测试 HTTP 入口连通：
```bash
curl -i http://apitest.gendaogg.xyz/health
```

---

## 第 5 步：一条命令免费申请 SSL 证书并配置自动续期

执行 Certbot 自动签发并改写 Nginx 配置：
```bash
sudo certbot --nginx -d apitest.gendaogg.xyz
```
按终端提示输入你的邮箱（用于到期预警通知）、同意条款（`Y`），Certbot 会自动完成：
1. 通过 `http://apitest.gendaogg.xyz/.well-known/acme-challenge/` 完成域名所有权校验；
2. 签发免费 Let's Encrypt SSL 证书到 `/etc/letsencrypt/live/apitest.gendaogg.xyz/`；
3. 自动给 Nginx 加上 443 SSL 监听与 80 → 443 强制跳转并重载 Nginx。

*(可选加固)* 如果希望启用 HSTS、Gzip 与 TLS 1.2/1.3 强加密套件，可直接用仓库里的完整生产配置替换后重载：
```bash
# Ubuntu / Debian：
sudo cp deploy/nginx-host-ssl.conf /etc/nginx/sites-available/apitest.gendaogg.xyz
# CentOS / Alibaba Cloud Linux：
# sudo cp deploy/nginx-host-ssl.conf /etc/nginx/conf.d/apitest.gendaogg.xyz.conf

sudo nginx -t && sudo systemctl reload nginx
```

验证自动续期定时任务是否正常：
```bash
sudo certbot renew --dry-run
```
看到 `Congratulations, all simulated renewals succeeded` 即表示永久自动续期已就绪！

---

## 第 6 步：上线验收清单

1. 浏览器访问 `https://apitest.gendaogg.xyz`，地址栏显示安全锁标志；
2. 若开启了 `AUTH_ENABLED=true`，弹窗中先切到「注册新账号」完成首个管理员注册（首个账号自动获得 `admin` 角色）；面试官访问时可直接点左下角「只读访客体验」；
3. 访问 `https://apitest.gendaogg.xyz/docs` 检查 Swagger API 文档；
4. **内置靶场体验提示**：在「项目与环境」创建环境时，`Base URL` 填写 **`http://127.0.0.1:8000`**（容器内后端自访速度最快，且在 `SSRF_ALLOWED_HOSTS` 白名单内）或 **`https://apitest.gendaogg.xyz`** 均可跑通完整链式测试与 AI 根因诊断！

---

## 日常更新与未来挂载第 2 个网站

### 后续更新本平台代码：
```bash
cd ~/ai-api-test-platform
git pull origin main
docker compose up -d --build
```

### 未来在同一台 2 核 2G 上再挂其他网站（零冲突）：
- 新项目 Docker 映射到 `127.0.0.1:8089`（或纯静态站直接放 `/var/www/site2`）；
- 在宿主机 Nginx 新建一份 `server_name site2.gendaogg.xyz;` 的配置；
- 执行 `sudo certbot --nginx -d site2.gendaogg.xyz`，1 分钟即可拥有第二个 HTTPS 网站！
