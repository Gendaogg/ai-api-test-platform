# 分步动手开发路线图 (ROADMAP.md)

> **使用方式**：在 Antigravity 中打开本项目目录后，按顺序每次只做 **1 个小任务**。先让 AI 讲思路 → 自己动手写 → 让 AI Review + 跑测试验证 → 回答面试追问 → 打勾进入下一步。

---

## 阶段 0：开发环境与基础脚手架

- [x] **0.1 初始化 Python 虚拟环境与依赖**
  - **目标文件**：`backend/requirements.txt`、本地 `.venv`、`.env`
  - **动手步骤**：创建 Python 3.11+ 虚拟环境，安装 `fastapi`, `uvicorn[standard]`, `sqlalchemy`, `pydantic-settings`, `httpx`, `jsonpath-ng`, `pytest`, `openai`；复制 `.env.example` 为 `.env`。
  - **验收标准**：终端执行 `python --version`、`pytest --version` 均正常输出。
  - **面试要点**：为什么要用虚拟环境与锁定依赖版本？

- [x] **0.2 配置管理与数据库连接层**
  - **目标文件**：`backend/app/core/config.py`、`backend/app/core/database.py`、`backend/app/main.py`
  - **动手步骤**：使用 `pydantic-settings` 读取 `.env`；配置 SQLAlchemy 2.0 `create_engine`、`SessionLocal`、`Base` 与 `get_db` 依赖；写一个最小 `/health` 健康检查路由。
  - **验收标准**：`uvicorn app.main:app --reload` 启动成功，访问 `http://127.0.0.1:8000/health` 返回 200。
  - **面试要点**：SQLite 在多线程（FastAPI）下为什么要配 `check_same_thread=False`？`yield` 依赖注入如何保证 Session 自动关闭？

---

## 阶段 1：核心测试执行引擎与数据模型（测开最核心加分项）

> 这一阶段 `app/engine/` 保持**纯 Python、零框架耦合**，每写完一个模块就立刻写对应的 `pytest` 单元测试。

- [x] **1.1 设计 6 张 ORM 数据表模型**
  - **目标文件**：`backend/app/models/`（`project.py`, `environment.py`, `endpoint.py`, `test_case.py`, `execution.py`, `__init__.py`）
  - **动手步骤**：对照 `SPEC.md` 第 3 节，用 SQLAlchemy 2.0 写出 6 张表（`projects`, `environments`, `api_endpoints`, `test_cases`, `execution_tasks`, `execution_logs`），启动时自动建表。
  - **验收标准**：启动后端后本地生成 `test_platform.db`，6 张表结构与外键关系完整。
  - **面试要点**：为什么把 Headers/Body/提取规则/断言规则设计成 JSON 字段而不是拆成多张子表？

- [x] **1.2 实现变量上下文与递归渲染器 (`context.py`)**
  - **目标文件**：`backend/app/engine/context.py`、`backend/tests/test_context.py`
  - **动手步骤**：实现 `RuntimeContext` 类，支持 `env_vars` 与 `runtime_vars` 两层优先级；用正则 `\{\{\s*([a-zA-Z0-9_]+)\s*\}\}` 递归渲染字符串、字典、列表；实现“纯变量占位符保留原数据类型（如 int/bool），嵌入式占位符转字符串拼接”。
  - **验收标准**：`pytest tests/test_context.py` 覆盖普通替换、优先级覆盖、嵌套 dict/list、类型保留、缺失变量保持原样等场景且全绿。
  - **面试要点**：接口自动化中 `"user_id": "{{uid}}"` 替换后变成字符串 `"1001"` 导致后端类型校验失败，你怎么解决？

- [x] **1.3 实现多源变量提取器 (`extractor.py`)**
  - **目标文件**：`backend/app/engine/extractor.py`、`backend/tests/test_extractor.py`
  - **动手步骤**：实现 `extract_variables(response_data, rules)`，支持从 `body`（`jsonpath-ng`）、`header`（大小写不敏感）、`status_code` 提取变量；提取失败时记录警告而不崩溃。
  - **验收标准**：`pytest tests/test_extractor.py` 覆盖 JSONPath 正常/数组/不存在路径、Header 大小写不敏感、非 JSON 响应体兜底。
  - **面试要点**：上游接口提取失败时，为什么不直接抛异常中断整个测试任务？

- [x] **1.4 实现多维度断言校验器 (`assertion.py`)**
  - **目标文件**：`backend/app/engine/assertion.py`、`backend/tests/test_assertion.py`
  - **动手步骤**：实现 `evaluate_assertions(response_data, rules)`，支持 `status_code` / `jsonpath` / `response_time` 三种类型与 `eq`, `neq`, `contains`, `exists`, `lt`, `gt` 六种操作符，返回标准化的明细结果列表。
  - **验收标准**：`pytest tests/test_assertion.py` 覆盖全部操作符的正向与失败分支。
  - **面试要点**：单条用例有 5 条断言时，第 1 条失败了应该立刻停止还是全部跑完？为什么？

- [x] **1.5 实现基于 HTTPX 的单用例/链式执行器 (`executor.py`)**
  - **目标文件**：`backend/app/engine/executor.py`、`backend/tests/test_executor.py`
  - **动手步骤**：串联 `context` → 拼装 URL/Headers/Params/Body → `httpx.Client` 发请求并记录耗时 → `extractor` 更新上下文 → `assertion` 计算结果 → 返回执行快照（响应体超 10KB 截断）。
  - **验收标准**：用 `httpx.MockTransport` 编写单测，不依赖真实网络即可验证“登录提取 Token → 下游接口携带 Token 鉴权通过”的链式流程。
  - **面试要点**：如何对发 HTTP 请求的测试引擎本身做单元测试？（MockTransport / 依赖注入）

---

## 阶段 2：后端业务接口、Swagger 解析与内置靶场

- [x] **2.1 内置演示靶场接口 (`/api/mock-target/`)**
  - **目标文件**：`backend/app/api/mock_target.py`
  - **动手步骤**：实现 3 个模拟业务接口：① `POST /login` 返回模拟 Token；② `GET /orders/{order_id}` 校验 `Authorization: Bearer <token>`；③ `GET /buggy-item` 故意返回 500 或字段异常，方便后续演练 AI 失败诊断。
  - **验收标准**：在 Swagger `/docs` 中能跑通登录拿 Token 再查订单。
  - **面试要点**：为什么在平台里内置靶场接口？

- [x] **2.2 项目、环境、接口与测试用例 CRUD**
  - **目标文件**：`backend/app/schemas/`、`backend/app/api/`（`projects.py`, `envs.py`, `endpoints.py`, `cases.py`）
  - **动手步骤**：编写 Pydantic 请求/响应 Schema 与对应 RESTful 路由，支持用例批量保存（`/api/cases/batch`）与按 `order_index` 排序查询。
  - **验收标准**：在 `/docs` 能完整创建项目 → 环境 → 接口 → 用例。
  - **面试要点**：FastAPI 中 ORM Model 和 Pydantic Schema 为什么要分开写？

- [x] **2.3 Swagger / OpenAPI JSON 自动解析导入**
  - **目标文件**：`backend/app/services/swagger_parser.py`
  - **动手步骤**：解析 OpenAPI 3.0 的 `paths`（支持把 FastAPI 自己生成的 `/openapi.json` 导入进来！），提取 `method`、`path`、`summary`、参数与请求体示例并批量入库。
  - **验收标准**：把本平台自己的 `/openapi.json` 喂给导入接口，成功批量生成 `api_endpoints` 记录。
  - **面试要点**：解析 OpenAPI 文档时遇到 `$ref` 引用怎么处理？

- [x] **2.4 异步执行调度服务与 Webhook 入口**
  - **目标文件**：`backend/app/services/runner_service.py`、`backend/app/api/tasks.py`、`backend/app/api/webhook.py`
  - **动手步骤**：实现 `POST /api/tasks/run`（创建 `pending` 任务 + 加入 `BackgroundTasks` 立刻返回 `task_id`）；在后台函数中**新建独立 `SessionLocal()`** 串行执行用例并写入 `execution_logs`；实现带 `X-Webhook-Token` 校验的 `/api/webhook/trigger/{project_id}`。
  - **验收标准**：触发靶场登录+查订单+报错接口 3 条用例，轮询 `GET /api/tasks/{task_id}` 能看到 2 通过 1 失败的完整快照。
  - **面试要点**：**必考题**——为什么 `BackgroundTasks` 不能直接用路由层的 `db: Session`？如果并发执行大批量用例，后续如何演进到 Celery/Redis？

---

## 阶段 3：AI 智能用例生成与失败根因诊断

- [x] **3.1 AI 结构化测试用例生成（带校验与重试）**
  - **目标文件**：`backend/app/schemas/ai.py`、`backend/app/services/ai_service.py`、`POST /api/endpoints/{eid}/ai-generate-cases`
  - **动手步骤**：用 `openai` SDK 对接 DeepSeek / 通义千问；设计覆盖 `functional` / `boundary` / `security` 三类场景的 Prompt；开启 JSON 模式并用 Pydantic 模型 `AIGeneratedCaseList` 强校验；校验失败时把错误信息回传大模型重试（最多 2 次）；只返回预览不直接入库。
  - **验收标准**：对靶场接口点击生成，能稳定返回符合 Schema 的 5~8 条结构化用例。
  - **面试要点**：如何解决大模型输出格式不稳定、幻觉字段导致系统报错的问题？（JSON Mode + Pydantic + 错因回传重试 + Human-in-the-loop）

- [x] **3.2 失败用例一键 AI 根因诊断与缓存**
  - **目标文件**：`backend/app/services/ai_service.py`、`POST /api/logs/{log_id}/ai-diagnose`
  - **动手步骤**：组装失败日志的请求快照、响应状态/内容、断言失败明细和接口定义，生成固定三段式 Markdown 诊断报告，写入 `execution_logs.ai_diagnosis` 缓存（再次点击直接读缓存）。
  - **验收标准**：对靶场报错接口的失败日志触发诊断，返回清晰的根因与排查建议，第二次调用毫秒级返回。
  - **面试要点**：为什么要把诊断结果落库缓存？响应体很大时直接塞给大模型会有什么问题？（Token 成本与上下文截断）

---

## 阶段 4：Vue 3 前端界面与前后端联调

- [x] **4.1 初始化 Vue 3 + Vite + Element Plus 工程与路由**
  - **目标文件**：`frontend/`（`package.json`, `vite.config.js`, `src/api/request.js`, `src/router/index.js`）
  - **动手步骤**：搭建后台侧边栏布局，封装 Axios（配置开发代理 `/api` → `http://127.0.0.1:8000`）。
  - **验收标准**：`npm run dev` 启动后能正常请求后端 `/api/projects`。

- [x] **4.2 实现 4 个核心业务页面并完成联调**
  - **目标文件**：`ProjectEnvView.vue`、`EndpointView.vue`、`CaseSuiteView.vue`、`ReportView.vue`
  - **动手步骤**：逐页完成项目环境配置、Swagger 导入与 AI 生成预览勾选、用例编排与运行、报告轮询（直到 `completed`）与 Markdown 诊断抽屉渲染。
  - **验收标准**：在浏览器里点完“导入靶场接口 → AI 生成用例 → 勾选保存 → 链式执行 → 失败用例一键 AI 诊断”全闭环。

---

## 阶段 5：Docker 容器化、CI/CD 与简历复盘

- [x] **5.1 Docker Compose 容器化与 Nginx 反向代理**
  - **目标文件**：`backend/Dockerfile`、`frontend/Dockerfile`、`frontend/nginx.conf`、`docker-compose.yml`
  - **动手步骤**：配置 Nginx `/api/` 反向代理与 `proxy_read_timeout 120s`；配置容器内存限制（backend 512m / frontend 128m）与 SQLite 数据卷持久化。
  - **验收标准**：本地执行 `docker compose up --build` 后，仅通过一个端口即可访问完整前后端服务。
  - **面试要点**：为什么 Nginx 要调大 `proxy_read_timeout`？如何避免容器重启后 SQLite 数据丢失？

- [x] **5.2 GitHub Actions CI 流水线与文档沉淀**
  - **目标文件**：`.github/workflows/ci.yml`、`README.md`
  - **动手步骤**：配置 Push/PR 自动运行后端 `pytest` 单元测试；整理项目架构图、本地/Docker 启动说明、以及你在开发过程中真实遇到并解决的 2~3 个排错记录。
  - **验收标准**：推送到 GitHub 后 Actions 绿灯通过。

---

## 阶段 6：V2.0 引擎与安全底座增强（P0）

- [x] **6.1 执行引擎内置动态函数 (`{{$uuid}}` / `{{$timestamp}}` / `{{$random_email}}` / 签名函数)**
  - **目标文件**：`backend/app/engine/functions.py`、`backend/app/engine/context.py`、`backend/app/services/ai_service.py`、`backend/tests/test_context.py`
  - **动手步骤**：基于白名单注册表实现纯 Python 动态函数（严禁 `eval`），在 `RuntimeContext` 中支持纯占位符类型保留（如 `int`）与嵌入拼接，支持引用上下文变量作为函数参数（如 `{{$md5(password)}}`），同步升级 AI 生成 Prompt 告别注册用例 409 冲突。
  - **验收标准**：`pytest backend/tests/test_context.py` 覆盖无参/带参/上下文传参/引号逗号/非法函数兜底全绿。
  - **面试要点**：动态函数解析为什么严禁使用 `eval()`？如何保证动态生成的值既支持类型保留又不污染原有变量语法？

- [x] **6.2 执行引擎多维断言扩充（`header` / `cookie` / `json_schema` + `in` / `regex` / `length_*`）**
  - **目标文件**：`backend/app/engine/assertion.py`、`backend/app/schemas/test_case.py`、`backend/app/services/ai_service.py`、`frontend/src/views/CaseSuiteView.vue`、`backend/tests/test_assertion.py`
  - **动手步骤**：扩展断言类型与操作符，升级前端用例抽屉可视化配置与后端 Schema 校验，补齐单测。

- [x] **6.3 敏感信息脱敏（快照与 AI 诊断打码）与僵尸任务启动自愈**
  - **目标文件**：`backend/app/engine/sanitizer.py`、`backend/app/engine/executor.py`、`backend/app/services/ai_service.py`、`backend/app/main.py`、`backend/tests/test_sanitizer.py`
  - **动手步骤**：对 `Authorization`/`Cookie`/`password`/`token` 等敏感字段在落库快照和外发大模型前自动脱敏；在 `lifespan` 启动时自动修复容器重启遗留的 `pending`/`running` 僵尸任务。

- [x] **6.4 报告研发协同升级（失败请求一键复制 `cURL` + JUnit XML 导出接口）**
  - **目标文件**：`backend/app/api/tasks.py`、`frontend/src/views/ReportView.vue`、`backend/tests/test_report_export.py`
  - **动手步骤**：提供 JUnit XML 导出供 CI/CD 原生展示；报告页支持单条请求快照一键复制为可执行 `curl` 命令。

---

## 阶段 7：V2.0 架构深度与 AI 进阶（P1）

- [x] **7.1 测试套件（TestSuite）分层、上下文隔离与套件级并发执行**
- [x] **7.2 变量血缘图谱与断链静态检查（DAG 自动拓扑排序）**
- [x] **7.3 OpenAPI 变更 Diff 影响面分析与增量同步**
- [x] **7.4 AI 任务级失败聚类摘要与用例自愈 Patch**

---

## 阶段 8：V2.0 平台治理与 CI/CD 闭环（P2）

- [x] **8.1 轻量定时巡检（APScheduler）与飞书/钉钉告警推送**
- [x] **8.2 质量效能大盘（覆盖率/通过率/耗时趋势）与历史报告 Diff**
- [x] **8.3 JWT 登录鉴权、访客限流、SSRF 防护与 Alembic 数据库迁移**

---

## 阶段 9：V3.0 体验闭环、安全补漏、多协议与动态 AI 模型发现

- [x] **9.1 用例同步调试、报告重跑闭环与编排效率升级**
  - **目标文件**：`backend/app/engine/lineage.py`、`backend/app/services/runner_service.py`、`backend/app/api/cases.py`、`backend/app/api/tasks.py`、`frontend/src/views/CaseSuiteView.vue`、`frontend/src/views/ReportView.vue`、`frontend/src/views/ScheduleView.vue`
  - **核心落地**：用例编辑抽屉支持单步/带血缘前置依赖同步即时试跑（不污染正式报告）；补齐用例克隆、启停开关、JSON 格式化、13 个动态函数与环境变量速查、套件有序步骤上移/下移；报告页补齐一键重跑全部/仅重跑失败、删除报告、展示环境名、跳回编辑原用例、AI 自愈「应用并重跑失败」及巡检直达报告。
- [x] **9.2 安全细节补漏、访客只读态感知与一键初始化演示空间**
  - **目标文件**：`backend/app/core/config.py`、`backend/app/engine/sanitizer.py`、`backend/app/api/auth.py`、`backend/app/api/envs.py`、`backend/app/api/projects.py`、`frontend/src/stores/projectState.js`、`frontend/src/App.vue`、`frontend/src/views/ProjectEnvView.vue`、`frontend/src/views/DashboardView.vue`
  - **核心落地**：环境变量敏感值对 `viewer` 服务端强制脱敏、管理端默认掩码+明文切换，支持变量类型选择、复制环境与项目 AI 规范提示；新增 `ALLOW_PUBLIC_REGISTER` 公开注册开关；全站接入 `viewer` 只读横幅与写操作置灰；新增 `POST /api/projects/init-demo` 幂等一键初始化靶场演示项目。
- [x] **9.3 多协议请求体、cURL 导入、Tag 分组与数据库平滑迁移 (`0002_v3_usability`)**
  - **目标文件**：`backend/app/engine/executor.py`、`backend/app/engine/curl_parser.py`、`backend/app/services/swagger_parser.py`、`backend/app/api/endpoints.py`、`backend/app/core/database.py`、`backend/alembic/versions/0002_v3_usability_and_protocol.py`、`frontend/src/views/EndpointView.vue`
  - **核心落地**：引擎全面支持 JSON 对象/数组、`form-urlencoded`、`multipart` 文件上传、`raw` 文本及环境级 `default_headers`/`timeout_seconds`/`verify_ssl`；新增纯 Python `curl_parser.py` 一键导入 cURL；持久化 OpenAPI `tags`/Postman 目录并在接口列表聚合用例数支持下钻；补齐 Alembic `0002` 迁移与旧库幂等补列。
- [x] **9.4 基于 `LLM_BASE_URL/models` 的动态 AI 模型发现与缓存降级**
  - **目标文件**：`backend/app/services/ai_service.py`、`backend/app/schemas/ai.py`、`backend/app/api/endpoints.py`、`backend/tests/test_ai_service.py`、`frontend/src/views/EndpointView.vue`、`frontend/src/views/ReportView.vue`
  - **核心落地**：自动请求 OpenAI 兼容 `/models` 接口拉取当前接入点可用对话模型，内置 5 分钟内存 TTL 缓存、非对话模型过滤、SSRF 校验与 `.env` 优雅降级；前端模型选择器旁展示来源标签并支持 `?refresh=true` 一键手动刷新；全量后端单测增至 85 条（零警告）。
