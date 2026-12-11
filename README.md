# AI 驱动的轻量级接口自动化测试平台

一个面向测试开发（SDET）工程实践的轻量级接口自动化与质量效能平台，围绕 **用例编写耗时、多接口链式依赖难维护、失败排查成本高** 三大核心痛点，打通 **多格式接口文档契约导入（OpenAPI YAML/JSON & Postman）→ 白盒试跑 / 受控并发批量 AI 生成三类结构化用例 → 链式变量传递与多维断言 → 异步任务调度与报告 → AI 根因诊断缓存 → Docker 一键上云与 CI/CD Webhook 联动** 全链路闭环。

---

## 核心特性

- **纯 Python 可测执行引擎（`backend/app/engine/`）**：与 FastAPI / SQLAlchemy 彻底解耦，配备 **43 条 `pytest` 单元测试**（含 `httpx.MockTransport` 零网络链式单测）：
  - **两层变量上下文与递归渲染**：支持 `runtime_vars > env_vars` 优先级、纯占位符保留原数据类型（`int`/`bool`/`list`/`dict`）、以及**断言规则动态期望值渲染**（如 `$.email eq {{email}}`）。
  - **多源变量提取器**：支持 `body`（JSONPath）、`header`（大小写不敏感）、`cookie`（直接解析 `Set-Cookie`，解决局域网明文 HTTP 下带 `Secure` 标记的 Cookie 鉴权难题）与 `status_code`。
  - **多维度严格断言器**：支持 `status_code` / `jsonpath` / `response_time` 与 `eq`/`neq`/`contains`/`exists`/`lt`/`gt` 6 类操作符，规避 Python `True == 1`、`null` 字段存在性及空串 `bool("") == False` 误判。
  - **链式执行器**：复用单个 `httpx.Client` 串行执行，记录渲染后的完整请求快照与 10KB 响应体截断保护。
- **全格式接口文档契约导入**：
  - 自动识别 **OpenAPI 3.0/3.1（YAML / JSON）**、**Swagger 2.0（YAML / JSON）** 与 **Postman Collection v2.1（JSON）**，支持 **拖拽上传文件 / 粘贴文本 / 远程 URL** 三种入口。
  - 完整提取 AI 友好契约：自动拼接 `servers`/`basePath` 前缀、自动将 `{id}`/`:id` 转为 `{{id}}`、识别全类型 `securitySchemes`（Bearer / Basic / Cookie / Header API Key 并尊重 `security: []` 免鉴权）、递归展开 `$ref`（带 `visited` 防环检测）提取完整 `responses` 状态码与 `required`/`minLength`/`maxLength`/`enum`/`format` 校验约束写入接口说明，并支持自动回填 `info.description` 为项目全局规范。
- **数据驱动的可控 AI 测试能力（兼容阿里云百炼 / DeepSeek / OpenAI）**：
  - **结构化强校验与自修复重试**：Prompt 枚举与防幻觉红线 + JSON Mode + Pydantic `AIGeneratedCaseList` 强校验（强制覆盖 `functional`/`boundary`/`security`）+ 错因回传重试（最多 2 次）+ 人工预览勾选入库（Human-in-the-loop）。
  - **防幻觉上下文注入与白盒试跑**：自动注入项目全局规范、`available_env_vars`（仅传变量名不泄露密码）与 `project_path_vars`（自动对齐跨接口 `oid`/`uid` 命名）；提供独立试跑接口 `POST /api/endpoints/{id}/probe`，支持生成前先手动试跑一次确认真实状态码（如 201/204）与响应体再喂给 AI。
  - **受控并发批量 AI 生成**：前端跨页多选接口（单次上限 10 个），采用并发度为 2 的受控任务队列调度，支持实时进度条、随时中止、单接口失败重试、自动将 `login` 排最前 / `logout` 排最后，分组审核勾选后一次性原子入库。
  - **失败根因诊断与多模型动态切换**：生成固定三段式 Markdown 诊断报告，经 3000 字符二次截断保护 Token 并落库 `execution_logs.ai_diagnosis` 缓存；提供脱敏配置接口 `GET /api/ai/config` 支持前端查看生效接入点并动态切换模型 ID。
- **异步执行与 CI/CD 集成**：
  - `POST /api/tasks/run` 秒级返回 `202 Accepted`，`BackgroundTasks` 内部独立创建 `SessionLocal()` 严守数据库会话隔离；
  - 提供带 `X-Webhook-Token` 常量时间鉴权的 `POST /api/webhook/trigger/{project_id}` 供 CI/CD 流水线触发全量回归。
- **专业 B 端工作台（Vue 3 + Element Plus）**：
  - 固定顶栏与侧栏极简布局，全列表支持搜索与分页；
  - 用例编排页支持按关联接口/分类筛选、智能运行当前筛选范围、跨页勾选与原子批量删除（`POST /api/cases/batch-delete`）；
  - 测试报告页采用主从左右分栏（左历史任务分页 + 右 KPI 汇总、状态筛选、日志分页与 Markdown 诊断抽屉）。
- **内置演示靶场与低配云端部署**：
  - 内置 `/api/mock-target/`（登录返 Token、Bearer 鉴权与越权 403 订单查询、500 故障商品）开箱即演示；
  - Docker Compose 默认编排 `backend (512m)` + `frontend/Nginx (128m)` 与 SQLite 挂载卷持久化（2核2G 阿里云 ECS 实测常驻内存 <200MB），另附 `docker-compose.mysql.yml` 一键切换轻量 MySQL 8.0。

---

## 系统架构

```mermaid
flowchart LR
    User["浏览器 / CI 流水线"] --> Nginx["Nginx 反向代理 (:80)<br/>静态托管 + /api/ 120s 超时代理"]
    Nginx --> Vue["Vue 3 + Element Plus<br/>4 大工作台 + 批量 AI 并发队列"]
    Nginx --> API["FastAPI 路由层 (:8000)<br/>CRUD / 多格式导入 / Probe / Tasks / Webhook"]

    API --> BgTask["BackgroundTasks 后台调度<br/>独立 SessionLocal() 会话隔离"]
    BgTask --> Engine["纯 Python 执行引擎 (app/engine/)<br/>Context → Executor(httpx) → Extractor(JSONPath/Cookie) → Assertion"]
    Engine --> Target["真实被测服务 / 内置靶场<br/>/api/mock-target/*"]

    API --> AISvc["AI 服务层 (OpenAI 兼容 SDK)<br/>JSON Mode + Pydantic 重试 + 白盒试跑 + 诊断缓存"]
    AISvc --> LLM["阿里云百炼 / DeepSeek / OpenAI"]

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

# 2A. 轻量版启动（默认 SQLite 挂卷 ./data/test_platform.db，适配 2核2G 云服务器）
docker compose up -d --build

# 2B. 可选：同时在容器内启动 MySQL 8.0（已配置 innodb-buffer-pool-size=128M）
docker compose -f docker-compose.yml -f docker-compose.mysql.yml up -d --build
```

启动后访问 `http://<服务器公网IP>` 进入前端工作台，`http://<服务器公网IP>/docs` 查看 Swagger API 文档。

### 方式二：本地开发联调（适合测试局域网内网接口）

```bash
# 1. 后端初始化与启动（项目根目录）
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
cp .env.example .env
uvicorn app.main:app --app-dir backend --reload

# 2. 运行全部后端单元测试（43 条，无需数据库与外网）
PYTHONPATH=backend pytest backend/tests/ -v

# 3. 前端启动（新开终端）
cd frontend
npm install
npm run dev
# 访问 http://127.0.0.1:5173
```

### 1 分钟内置靶场全链路体验

1. **项目与环境**：新建项目，创建环境 `local`（`Base URL` 填 `http://127.0.0.1:8000`），添加全局变量 `username=tester01`、`password=123456`。
2. **接口管理**：点击「导入文档」→「填入本平台内置靶场文档」一键导入 3 个靶场接口；勾选多个接口点「批量 AI 生成」（或单接口点「AI 生成用例」并可先「试跑一次」），审核勾选后批量入库。
3. **用例编排**：按接口筛选或全量查看用例，确认登录提取 `token` 排在最前、下游订单接口携带 `Authorization: Bearer {{token}}`，点击「运行全部」。
4. **测试报告**：自动轮询至完成，展开对比请求快照与断言明细，对 500 故障接口点击「AI 根因诊断」体验三段式 Markdown 归因与二次点击毫秒级缓存。

---

## 真实开发排错与数据驱动优化沉淀

1. **Swagger UI 中填入完整 `Authorization: Bearer ...` 仍返回 401**
   - **根因**：OpenAPI 3.0 规范将 `Authorization`、`Accept`、`Content-Type` 列为协议保留头，Swagger UI 会静默丢弃定义在普通 `parameters (in: header)` 中的 `Authorization`。
   - **解决**：改用 FastAPI 标准 `HTTPBearer(auto_error=False)` 安全方案，并在解析器中完整支持 `Bearer` / `Cookie` / `Header` API Key 鉴权自动补全。

2. **局域网明文 HTTP 测试带 `Secure` 标记的 `Set-Cookie` 鉴权接口**
   - **现象**：真实 Spring Boot 项目跑在局域网 `http://192.168.x.x:8080`，登录返回 `Set-Cookie: SESSION_ID=...; Secure; HttpOnly`，`httpx.Client` 按 RFC 6265 在明文 HTTP 下拒绝自动携带 `Secure` Cookie，导致下游全部 401。
   - **解决**：在执行引擎新增 `source="cookie"` 提取源，直接用 `http.cookies.SimpleCookie` 解析 `Set-Cookie` 提取纯净 `SESSION_ID` 值，由下游用例通过 `Cookie: SESSION_ID={{session_id}}` 显式透传，并补充了对应零网络单元测试。

3. **`exists` 断言遇到 `expected: ""` 反向误判与动态期望值未渲染**
   - **现象**：真实回归中登录返回 `HTTP 200` 且 `$.id` 明确存在，但因 AI 将 `exists` 的 `expected` 填为空字符串 `""`，引擎 `bool("")` 算出 `False` 导致反判为“期望字段不存在”；同时断言中的 `expected: "{{email}}"` 未被上下文渲染。
   - **解决**：修复 `assertion.py` 将 `None` 和空串统一视为期望存在（`True`），在 `executor.py` 中对 `assertions` 执行前置 `context.render()`，并补齐回归单测。

4. **数据驱动的 AI 断言防幻觉迭代（真实项目实测复盘）**
   - **现象**：初期直接将精简文档喂给大模型时，出现照抄 Prompt 示例字段（`$.code`）、臆造变量名（`{{global_test_email}}`）、上下游变量断链（`org_id` vs `{{oid}}`）、枚举首项硬编码 `eq`（`$.role eq "ROOT"`）与登出排在中间导致后续全 401 等问题。
   - **解决**：形成 4 层系统化治理——① 升级 OpenAPI 解析器完整提取 `servers`、`responses` 和字段长度/必填/枚举约束；② 自动向 AI 注入 `available_env_vars`（仅键名）与 `project_path_vars`；③ 新增白盒「手动试跑一次」接口与面板，先确认真实状态码（201/204）再喂给 AI；④ 批量生成自动排序 `login` 最前、`logout` 最后。实测中还借由契约测试真实揪出了后端与文档的 3 处不一致（含 1 个未判空导致的 `NullPointerException` 500 缺陷）。

5. **Vue 3 模板文案中 `{{token}}` 导致 `vite build` 失败**
   - **根因**：Vue 模板词法分析器遇到内层 `}}` 提前闭合插值表达式导致字符串字面量截断。
   - **解决**：使用 `<span v-pre>{{token}}</span>` 跳过编译，完整保留占位符文案。

6. **`.env` 切换大模型不生效与 MySQL 8.0 JSON 列兼容**
   - **解决**：明确 `uvicorn --reload` 与 `docker compose restart` 均不重载 `.env`（需重启进程或 `docker compose up -d` 重建容器），新增脱敏 `GET /api/ai/config` 与前端动态切模型功能；MySQL 8.0 JSON 列统一采用 Python 侧可调用默认值 `default=dict`/`default=list`，并配置 `pool_pre_ping=True` 与 `pool_recycle=3600` 避免空闲断连。

---

## 项目文档导航

- [SPEC.md](./SPEC.md)：完整核心技术方案（目录规范、6 张表结构、引擎与 AI 设计、API 契约）
- [ROADMAP.md](./ROADMAP.md)：分步开发路线图与验收/面试复盘清单（0.1 ~ 5.2 已全部完成）
- [AGENTS.md](./AGENTS.md)：AI 导师带教协作规则与技术红线
