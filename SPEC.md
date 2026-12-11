# AI 驱动的轻量级接口自动化测试平台 — 核心技术方案 (SPEC.md)

## 1. 项目定位与技术约束

本项目是一个面向测试开发（SDET）场景的轻量级接口自动化与质量效能平台。核心解决三个工程痛点：**接口用例编写耗时、多接口链式依赖难维护、失败排查成本高**，并结合大模型能力实现“功能 + 边界 + 基础安全”用例自动生成与报错根因诊断。

### 1.1 技术栈选型

| 层级 | 技术选型 | 说明与工程约束 |
| --- | --- | --- |
| **后端框架** | Python 3.11+ / FastAPI / Pydantic v2 | 全量使用类型注解与 Pydantic 数据校验；统一 RESTful 响应结构。 |
| **ORM 与数据库** | SQLAlchemy 2.0 + SQLite（开发） / MySQL 8.0（生产可选） | 通过 `.env` 中的 `DATABASE_URL` 无缝切换；适配 2核2G 云服务器低内存环境。 |
| **测试执行引擎** | `httpx` + `jsonpath-ng` + `pytest` | 执行引擎必须与 FastAPI 路由完全解耦，独立存放于 `app/engine/`，便于编写单元测试。 |
| **AI 接入层** | `openai` 官方 Python SDK（兼容 DeepSeek / 通义千问等） | 模型地址、Key、模型名全部从环境变量读取，严禁硬编码。 |
| **前端界面** | Vue 3 + Vite + Element Plus + Axios | 简洁的后台管理风格，重点突出交互闭环，不做过度花哨的动效。 |
| **部署与 CI/CD** | Docker + Docker Compose + Nginx + GitHub Actions | 支持一键容器化启动与 Webhook 触发回归测试。 |

### 1.2 核心工程红线（开发与 AI 辅助必须遵守）

1. **后台任务会话隔离**：FastAPI 的 `BackgroundTasks` 执行异步测试任务时，**严禁复用路由层的 DB Session**，必须在后台函数内部通过 `SessionLocal()` 创建独立数据库会话并确保 `finally` 关闭。
2. **AI 输出强约束**：所有大模型生成测试用例的调用，必须使用 JSON 模式并经 Pydantic 模型强校验；解析失败时自动重试（最多 2 次），严禁将不可控的纯文本直接入库。
3. **测试引擎纯净化**：变量替换、提取器、断言器均为纯 Python 模块，必须配备完整的 `pytest` 单元测试，覆盖率作为项目核心亮点。

## 2. 工程目录规范

```text
ai-api-test-platform/
├── SPEC.md                        # 本技术方案文档
├── ROADMAP.md                     # 分步动手开发路线图与验收/面试清单
├── AGENTS.md                      # AI 导师带教协作规则（不直接代劳）
├── README.md                      # 项目说明与启动指引
├── .env.example                   # 环境变量模板（LLM_API_KEY, LLM_BASE_URL, DATABASE_URL 等）
├── docker-compose.yml             # 编排 backend + frontend(nginx) [+ 可选 mysql]
├── .github/
│   └── workflows/
│       └── ci.yml                 # 代码提交自动跑 pytest 单测 + 触发部署/回归
├── backend/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py                # FastAPI 入口、CORS 配置、全局异常处理
│   │   ├── core/
│   │   │   ├── config.py          # pydantic-settings 配置管理
│   │   │   ├── database.py        # Engine / SessionLocal / Base
│   │   │   └── logger.py          # 结构化日志配置
│   │   ├── models/                # SQLAlchemy ORM 表模型
│   │   ├── schemas/               # Pydantic 请求/响应/AI结构化输出模型
│   │   ├── api/                   # FastAPI 路由层（projects, envs, endpoints, cases, tasks, webhook, mock_target）
│   │   ├── services/
│   │   │   ├── swagger_parser.py  # OpenAPI 3.0 / Swagger 2.0 JSON 解析入库
│   │   │   ├── ai_service.py      # AI 用例生成（带重试）与失败归因诊断
│   │   │   └── runner_service.py  # 调度执行引擎并持久化测试报告
│   │   └── engine/                # 【核心】独立测试执行引擎
│   │       ├── context.py         # 运行时上下文与 {{var}} 变量渲染器
│   │       ├── extractor.py       # JSONPath / Header / Status 提取器
│   │       ├── assertion.py       # 多维度断言校验器
│   │       └── executor.py        # 单用例与用例链式执行器（基于 httpx）
│   └── tests/                     # 平台自身引擎的 Pytest 单元测试（测开核心加分项）
│       ├── test_context.py
│       ├── test_extractor.py
│       └── test_assertion.py
└── frontend/
    ├── Dockerfile
    ├── nginx.conf                 # 静态资源托管 + /api/ 反向代理至 backend:8000
    ├── package.json
    └── src/
        ├── api/                   # Axios 封装与接口定义
        ├── views/
        │   ├── ProjectEnvView.vue # 项目与环境（BaseURL/全局变量）管理
        │   ├── EndpointView.vue   # 接口管理 + Swagger 导入 + AI 一键生成用例
        │   ├── CaseSuiteView.vue  # 用例编排（顺序、提取、断言）+ 一键触发执行
        │   └── ReportView.vue     # 报告列表、明细对比、AI 失败归因抽屉
        └── router/
```

## 3. 数据库表结构设计

采用 6 张核心表支撑完整业务闭环，复杂结构（如 Headers、Body、提取规则、断言规则）采用 JSON 字段存储以保持 Schema 简洁灵活。

### 3.1 `projects`（项目表）

| 字段名 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `id` | Integer | PK, AutoInc | 项目 ID |
| `name` | String(100) | Not Null, Unique | 项目名称 |
| `description` | Text | Nullable | 项目描述 |
| `created_at` | DateTime | Default Now | 创建时间 |

### 3.2 `environments`（环境与全局变量表）

| 字段名 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `id` | Integer | PK, AutoInc | 环境 ID |
| `project_id` | Integer | FK -> projects.id | 所属项目 |
| `name` | String(50) | Not Null | 环境名（如 `dev`, `staging`） |
| `base_url` | String(255) | Not Null | 基础域名（如 `https://api.example.com`） |
| `variables` | JSON | Default `{}` | 环境级全局变量，如 `{"username": "test01"}` |

### 3.3 `api_endpoints`（接口定义表）

| 字段名 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `id` | Integer | PK, AutoInc | 接口 ID |
| `project_id` | Integer | FK -> projects.id | 所属项目 |
| `name` | String(150) | Not Null | 接口名称（如“用户登录”） |
| `method` | String(10) | Not Null | GET / POST / PUT / DELETE / PATCH |
| `path` | String(255) | Not Null | 路径（如 `/api/v1/login`） |
| `headers_schema` | JSON | Default `{}` | 默认请求头或文档定义 |
| `params_schema` | JSON | Default `{}` | Query 参数定义 |
| `body_schema` | JSON | Default `{}` | Request Body 示例或 JSON Schema |
| `description` | Text | Nullable | 接口业务说明（供 AI 生成用例参考） |

### 3.4 `test_cases`（测试用例表）

| 字段名 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `id` | Integer | PK, AutoInc | 用例 ID |
| `project_id` | Integer | FK -> projects.id | 所属项目 |
| `endpoint_id` | Integer | FK -> api_endpoints.id | 关联接口 |
| `name` | String(150) | Not Null | 用例名称 |
| `category` | String(30) | Default `functional` | 分类：`functional`（正向）/ `boundary`（边界异常）/ `security`（安全合规） |
| `order_index` | Integer | Default 0 | 执行顺序（越小越先执行，用于保证登录前置等依赖） |
| `request_headers` | JSON | Default `{}` | 实际请求头（支持 `{{token}}` 占位符） |
| `request_params` | JSON | Default `{}` | 实际 Query 参数 |
| `request_body` | JSON | Default `{}` | 实际 JSON 请求体 |
| `extractors` | JSON | Default `[]` | 变量提取规则列表（格式见第 4 节） |
| `assertions` | JSON | Default `[]` | 断言规则列表（格式见第 4 节） |
| `is_ai_generated` | Boolean | Default False | 标记是否由 AI 生成 |

### 3.5 `execution_tasks`（测试执行任务/报告主表）

| 字段名 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `id` | Integer | PK, AutoInc | 任务/报告 ID |
| `project_id` | Integer | FK -> projects.id | 所属项目 |
| `env_id` | Integer | FK -> environments.id | 执行环境 |
| `status` | String(20) | Default `pending` | `pending` / `running` / `completed` / `failed` |
| `trigger_source` | String(20) | Default `manual` | `manual`（手动） / `webhook`（CI/CD 触发） |
| `total_count` | Integer | Default 0 | 总用例数 |
| `passed_count` | Integer | Default 0 | 通过数 |
| `failed_count` | Integer | Default 0 | 失败数 |
| `duration_ms` | Integer | Default 0 | 总耗时（毫秒） |
| `created_at` | DateTime | Default Now | 触发时间 |
| `finished_at` | DateTime | Nullable | 结束时间 |

### 3.6 `execution_logs`（单条用例执行明细表）

| 字段名 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `id` | Integer | PK, AutoInc | 明细 ID |
| `task_id` | Integer | FK -> execution_tasks.id | 所属任务 |
| `case_id` | Integer | FK -> test_cases.id | 所属用例 |
| `case_name` | String(150) | Not Null | 执行时的用例名快照 |
| `status` | String(20) | Not Null | `passed` / `failed` / `error` |
| `request_snapshot` | JSON | Not Null | 渲染变量后的真实 URL、Headers、Params、Body |
| `response_status` | Integer | Nullable | HTTP 状态码 |
| `response_time_ms` | Integer | Default 0 | 响应耗时（ms） |
| `response_body` | Text | Nullable | 响应体文本（超过 10KB 做截断保护） |
| `extracted_vars` | JSON | Default `{}` | 本步提取出的变量键值对 |
| `assertion_results` | JSON | Default `[]` | 每条断言的期望值、实际值及是否通过 |
| `error_message` | Text | Nullable | 请求异常信息（如超时、DNS 失败） |
| `ai_diagnosis` | Text | Nullable | AI 失败归因分析结果（按需触发后落库缓存） |

## 4. 核心引擎与 AI 模块详细设计

### 4.1 变量上下文与渲染规则 (`engine/context.py`)

- **优先级机制**：`运行时提取变量 (runtime_vars)` > `环境全局变量 (env_vars)`。
- **递归替换**：支持对 URL 路径、Headers、Query Params 以及嵌套的 JSON Body（dict/list）递归扫描正则 `\{\{\s*([a-zA-Z0-9_]+)\s*\}\}`。
- **类型保留**：如果整个字符串就是一个变量（如 `"user_id": "{{uid}}"` 且上下文中 `uid` 为整数 `1001`），替换后保留整数类型 `1001`；如果嵌入在字符串内（如 `"Bearer {{token}}"`），则转为字符串拼接。

### 4.2 变量提取规则格式 (`engine/extractor.py`)

`test_cases.extractors` 字段严格遵循以下 JSON 数组结构：

```json
[
  {
    "var_name": "token",
    "source": "body",
    "expression": "$.data.access_token"
  },
  {
    "var_name": "trace_id",
    "source": "header",
    "expression": "X-Trace-Id"
  }
]
```

- `source` 支持：`body`（使用 `jsonpath-ng` 解析 JSON）、`header`（大小写不敏感匹配响应头）、`status_code`。
- 若提取失败，记录警告日志但不直接中断整个 Task，交由后续断言或依赖用例暴露问题。

### 4.3 断言规则格式 (`engine/assertion.py`)

`test_cases.assertions` 字段严格遵循以下 JSON 数组结构：

```json
[
  {
    "type": "status_code",
    "operator": "eq",
    "expected": 200
  },
  {
    "type": "jsonpath",
    "expression": "$.code",
    "operator": "eq",
    "expected": 0
  },
  {
    "type": "response_time",
    "operator": "lt",
    "expected": 500
  }
]
```

- `operator` 支持：`eq`（等于）、`neq`（不等于）、`contains`（包含）、`exists`（字段存在）、`lt`（小于）、`gt`（大于）。
- 每条断言返回统一结构：`{"rule": ..., "actual": ..., "passed": true/false, "message": "..."}`。只有全部断言为 `true` 时，该用例才判定为 `passed`。

### 4.4 异步链式执行流 (`services/runner_service.py`)

1. 用户（或 Webhook）请求 `POST /api/tasks/run`，接口立刻创建一条 `status="pending"` 的 `execution_tasks` 记录，将执行函数加入 FastAPI `BackgroundTasks`，立即返回 `task_id`。
2. 后台任务启动：更新状态为 `running`，初始化 `RuntimeContext(env.variables)`。
3. 按 `order_index ASC, id ASC` 顺序遍历选中用例，使用单个 `httpx.Client` / `httpx.AsyncClient`（默认超时 10 秒）串行发送请求，确保前置接口提取的 Token 能稳定传递给下游接口。
4. 每跑完一条用例，执行提取器更新上下文、执行断言器计算结果，写入 `execution_logs`。
5. 全部完成后，汇总 `passed_count`、`failed_count`、`duration_ms`，更新 `execution_tasks` 状态为 `completed`。

### 4.5 AI 能力层设计 (`services/ai_service.py`)

#### 场景 A：AI 智能用例生成

- **输入**：`api_endpoints` 的方法、路径、参数 Schema 与业务说明。
- **Prompt 策略**：要求模型扮演资深测试开发工程师，针对该接口输出 **5~8 条**测试用例，必须覆盖三类场景：
  1. `functional`：标准正向业务流；
  2. `boundary`：必填字段缺失、空字符串、非法数据类型、超长参数；
  3. `security`：未携带鉴权 Header、篡改资源 ID 测试越权（IDOR）、常见特殊字符/SQL 注入试探载荷。
- **结构化校验与兜底**：调用大模型时开启 `response_format={"type": "json_object"}`，使用 Pydantic 模型 `AIGeneratedCaseList` 解析返回结果。若 JSON 解析或字段校验报错，将报错信息附带回传给大模型触发重试，最多重试 2 次；仍失败则向前端返回明确的友好错误提示。
- **安全入库机制**：AI 生成的用例先返回给前端预览，由用户勾选确认后再批量调用保存接口入库（Human-in-the-loop，体现测试工程严谨性）。

#### 场景 B：失败用例一键 AI 诊断

- **输入**：`execution_logs` 中的 `request_snapshot`、`response_status`、`response_body`、`assertion_results`、`error_message` 以及对应接口定义。
- **输出**：Markdown 格式的诊断报告，固定包含三段：**① 核心失败原因推测**、**② 责任归属倾向（前端/用例构造问题 vs 后端服务异常 vs 环境/鉴权问题）**、**③ 具体排查步骤建议**。生成后存入 `execution_logs.ai_diagnosis` 缓存，避免重复消耗 Token。

## 5. 核心 REST API 接口契约

| 模块 | Method | Endpoint | 功能说明 |
| --- | --- | --- | --- |
| **项目/环境** | GET / POST | `/api/projects` | 项目列表与创建 |
|  | GET / POST / PUT | `/api/projects/{pid}/envs` | 环境（BaseURL 与全局变量）管理 |
| **接口管理** | GET / POST | `/api/projects/{pid}/endpoints` | 接口查询与手动录入 |
|  | POST | `/api/projects/{pid}/endpoints/import-swagger` | 上传或粘贴 OpenAPI JSON 批量解析导入 |
| **AI 用例** | POST | `/api/endpoints/{eid}/ai-generate-cases` | 调用大模型生成结构化预览用例（不直接落库） |
|  | POST | `/api/cases/batch` | 批量保存确认后的测试用例 |
|  | GET / PUT / DELETE | `/api/cases/{cid}` | 用例列表、编辑（含提取/断言/排序）与删除 |
| **执行与报告** | POST | `/api/tasks/run` | 传入 `project_id`, `env_id`, `case_ids`，异步触发执行 |
|  | POST | `/api/webhook/trigger/{project_id}` | **CI/CD 专用入口**（校验 Header 中的 `X-Webhook-Token`），触发全量回归 |
|  | GET | `/api/tasks/{task_id}` | 查询任务状态、汇总数据及所有 `execution_logs` 明细 |
|  | POST | `/api/logs/{log_id}/ai-diagnose` | 对单条失败明细触发 AI 根因诊断 |

## 6. 前端页面清单（极简闭环）

1. **项目与环境页**：切换当前项目，配置测试环境的 `base_url` 和全局变量（键值对表单）。
2. **接口与 AI 生成页**：展示接口列表；提供“导入 Swagger JSON”弹窗；每行提供“AI 生成用例”按钮，点击后弹出抽屉展示 AI 生成的正向/边界/安全用例，勾选后一键保存。
3. **用例编排与执行页**：按 `order_index` 展示用例（带分类标签区分功能/边界/安全），支持编辑请求参数、可视化增删“提取规则”和“断言规则”；顶部提供环境选择器和“运行选中用例”按钮。
4. **测试报告与 AI 诊断页**：展示历史任务列表与通过率；点进详情后用折叠面板展示每条用例的实际请求快照、响应体和断言结果；对失败用例高亮展示“AI 智能诊断”按钮并渲染 Markdown 分析结果。

## 7. 容器化与质量保障规范

- **低配云服务器（2核2G）适配**：
  - 默认 `docker-compose.yml` 仅启动 `backend`（限制内存 `512m`）和 `frontend`（Nginx 限制内存 `128m`），后端使用挂载卷持久化 SQLite 文件（`./data/test_platform.db`），整套服务常驻内存可控制在 **200MB 以内**。
  - 提供可选的 `docker-compose.mysql.yml` 覆盖文件，配置 `innodb_buffer_pool_size=128M` 防止 MySQL 触发 OOM。
- **Nginx 路由规则**：所有 `/api/` 请求反向代理至 `http://backend:8000/api/`，且调大 `proxy_read_timeout 120s`（防止 AI 生成用例耗时较长导致 Nginx 504 网关超时）。
- **内置靶场接口（演示利器）**：在后端额外挂一个 `/api/mock-target/` 迷你模拟业务路由（含登录返回 Token、需鉴权的查询订单接口、一个故意埋了 Bug 的报错接口），这样部署上云后，**面试官打开网站就能直接点按钮体验“提取 Token → 链式调用 → 失败用例 AI 诊断”全流程**，无需寻找外部第三方测试接口。
