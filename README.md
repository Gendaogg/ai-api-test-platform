# AI 驱动的轻量级接口自动化测试平台

一个面向测试开发（SDET）工程实践的轻量级接口自动化与质量效能平台，围绕 **用例编写耗时、多接口链式依赖难维护、失败排查成本高** 三大核心痛点，打通 **Swagger 自动导入 → AI 生成三类结构化用例 → 链式变量传递与多维断言 → 异步任务调度与报告 → AI 根因诊断缓存 → Docker 一键上云与 CI/CD Webhook 联动** 全链路闭环。

---

## 核心特性

- **纯 Python 可测执行引擎（`backend/app/engine/`）**：与 FastAPI / SQLAlchemy 彻底解耦，内置变量上下文递归渲染（支持纯占位符保留原数据类型）、JSONPath/Header/StatusCode 多源提取、6 类操作符严格断言、`httpx` 链式执行与 10KB 响应截断保护，配备 **35 条 `pytest` 单元测试**（含 `httpx.MockTransport` 零网络链式单测）。
- **OpenAPI 3.x / Swagger 2.0 自动导入**：递归解析 `$ref`（带 `visited` 防循环引用死递归）、兼容 Pydantic v2 `anyOf`/`allOf`、自动识别 `HTTPBearer` 鉴权并补全 `Authorization: Bearer {{token}}`，支持路径前缀筛选与 `(method, path)` 幂等去重。
- **可控的 AI 测试能力（兼容 DeepSeek / 阿里云百炼 / OpenAI）**：
  - **结构化用例生成**：Prompt 枚举约束 + JSON Mode + Pydantic 强校验（强制覆盖 `functional` / `boundary` / `security`）+ 错因回传自修复重试（最多 2 次）+ 预览勾选后批量入库（Human-in-the-loop）。
  - **失败根因诊断与缓存**：组装请求快照、响应体（3000 字符二次截断保护 Token）、断言失败明细与接口定义，生成固定三段式 Markdown 诊断报告并落库 `execution_logs.ai_diagnosis` 缓存；支持前端界面查看脱敏接入点并动态切换模型 ID。
- **异步执行与 CI/CD 集成**：`POST /api/tasks/run` 秒级返回 `202 Accepted`，后台 `BackgroundTasks` 内部独立创建 `SessionLocal()` 严格隔离数据库会话；提供带 `X-Webhook-Token` 常量时间鉴权的 `/api/webhook/trigger/{project_id}` 供 CI/CD 流水线触发全量回归。
- **内置演示靶场（`/api/mock-target/`）**：自带登录返 Token、Bearer 鉴权与越权校验订单查询、500 故障商品 3 个模拟接口，部署上云后开箱即演示全流程，零外部依赖与合规风险。
- **低配云服务器友好（2核2G 实测稳定运行）**：Docker Compose 默认编排 `backend (512m)` + `frontend/Nginx (128m)` 与 SQLite 挂载卷持久化（常驻内存 < 200MB），同时提供 `docker-compose.mysql.yml` 一键切换轻量 MySQL 8.0。

---

## 系统架构

```mermaid
flowchart LR
    User["浏览器 / CI 流水线"] --> Nginx["Nginx 反向代理 (:80)<br/>静态托管 + /api/ 120s 超时代理"]
    Nginx --> Vue["Vue 3 + Element Plus<br/>4 大业务工作台"]
    Nginx --> API["FastAPI 路由层 (:8000)<br/>CRUD / Swagger / Tasks / Webhook"]

    API --> BgTask["BackgroundTasks 后台调度<br/>独立 SessionLocal() 会话隔离"]
    BgTask --> Engine["纯 Python 执行引擎 (app/engine/)<br/>Context → Executor(httpx) → Extractor → Assertion"]
    Engine --> Target["被测服务 / 内置靶场<br/>/api/mock-target/*"]

    API --> AISvc["AI 服务层 (OpenAI 兼容 SDK)<br/>JSON Mode + Pydantic 校验重试 + 诊断缓存"]
    AISvc --> LLM["DeepSeek / 阿里云百炼 / OpenAI"]

    API --> DB[("SQLite 数据卷 / MySQL 8.0<br/>6 张核心业务表")]
    BgTask --> DB
```

---

## 快速启动指南

### 方式一：Docker Compose 一键部署（推荐云服务器）

```bash
# 1. 克隆仓库并准备环境变量
git clone <your-repo-url>
cd ai-api-test-platform
cp .env.example .env
# 编辑 .env，填入 LLM_API_KEY、LLM_BASE_URL、LLM_MODEL 与 WEBHOOK_TOKEN

# 2A. 轻量版启动（默认 SQLite 挂卷 ./data/test_platform.db，适配 2核2G）
docker compose up -d --build

# 2B. 可选：同时在容器内启动 MySQL 8.0（已配置 innodb-buffer-pool-size=128M）
docker compose -f docker-compose.yml -f docker-compose.mysql.yml up -d --build
```

启动后访问 `http://<服务器公网IP>` 进入前端工作台，`http://<服务器公网IP>/docs` 查看 Swagger API 文档。

### 方式二：本地开发联调

```bash
# 1. 后端初始化与启动（项目根目录）
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
cp .env.example .env
uvicorn app.main:app --app-dir backend --reload

# 2. 运行全部后端单元测试（35 条，无需数据库与外网）
PYTHONPATH=backend pytest backend/tests/ -v

# 3. 前端启动（新开终端）
cd frontend
npm install
npm run dev
# 访问 http://127.0.0.1:5173
```

### 1 分钟内置靶场全链路体验

1. **项目与环境**：新建项目，创建一个环境并将 `Base URL` 设为 `http://127.0.0.1:8000`，添加全局变量 `username=tester01`、`password=123456`。
2. **接口管理**：点击「导入 Swagger」→「填入本平台内置靶场文档」一键导入 3 个靶场接口；点击「AI 生成用例」预览并勾选保存。
3. **用例编排**：配置登录提取 `$.data.access_token` 为 `token`，下游订单接口携带 `Authorization: Bearer {{token}}`，点击「运行全部」。
4. **测试报告**：自动轮询至执行完成，展开对比请求快照与断言明细，对 500 故障接口点击「AI 根因诊断」体验三段式 Markdown 分析与二次点击毫秒级缓存。

---

## 开发实战排错沉淀

1. **Swagger UI 中填入完整 `Authorization: Bearer ...` 仍返回 401**
   - **现象**：靶场订单接口最初用 FastAPI 普通 `Header(...)` 接收 `authorization`，在 `/docs` 手动填入完整 Bearer Token 后后端收到的依然是 `None`。
   - **根因**：OpenAPI 3.0 规范规定 `Authorization`、`Accept`、`Content-Type` 属于保留头，Swagger UI 会静默丢弃定义在普通 `parameters (in: header)` 中的 `Authorization`。
   - **解决**：改用 FastAPI 标准 `HTTPBearer(auto_error=False)` 安全方案，同时在 `swagger_parser.py` 中解析 `securitySchemes`，导入靶场接口时自动补全 `Authorization: Bearer {{token}}`。

2. **Vue 3 模板提示文案中的 `{{token}}` 导致 `vite build` 编译失败**
   - **现象**：前端编辑抽屉写提示文案 `{{'{{token}}'}}` 时，Vite 报错 `Error parsing JavaScript expression: Unterminated string constant`。
   - **根因**：Vue 模板词法分析器在扫描插值边界时遇到内层的 `}}` 即提前结束插值，导致字符串字面量截断。
   - **解决**：使用 `<span v-pre>{{token}}</span>` 跳过该节点编译，完整保留字面占位符展示。

3. **切换 `.env` 中的大模型配置后未生效且缺少可观测性**
   - **现象**：修改 `.env` 切换至阿里云百炼接入点后，调用仍走旧配置且界面无法确认当前生效的模型与接入点。
   - **根因**：`uvicorn --reload` 仅监听 `.py` 文件变更、`docker compose restart` 不会重载 `.env`（需重启进程或 `docker compose up -d` 重建容器）。
   - **解决**：新增脱敏只读接口 `GET /api/ai/config`（仅展示 `base_url` 与前后 4 位脱敏 Key），并在前端用例生成与故障诊断抽屉支持实时查看接入状态与动态切换模型 ID。

4. **MySQL 8.0 与 SQLAlchemy 2.0 建表细节坑**
   - **现象**：MySQL 下 `JSON` 列不能直接设置字符串 `server_default="{}"`，且 PyCharm 自动补全易误导 `sqlalchemy.testing.schema.mapped_column`。
   - **解决**：统一从 `sqlalchemy.orm` 导入 `Mapped, mapped_column`，JSON 列使用 Python 侧可调用默认值 `default=dict` / `default=list`（避免可变对象共享），并在 `create_engine` 启用 `pool_pre_ping=True` 与 `pool_recycle=3600` 防止 MySQL 空闲断连。

---

## 项目文档导航

- [SPEC.md](./SPEC.md)：完整核心技术方案（目录规范、6 张表结构、引擎与 AI 设计、API 契约）
- [ROADMAP.md](./ROADMAP.md)：分步开发路线图与验收/面试复盘清单
- [AGENTS.md](./AGENTS.md)：AI 导师带教协作规则与技术红线
