# AI 驱动的轻量级接口自动化测试平台

一个面向测试开发（SDET）工程实践的轻量级接口自动化与质量效能平台，围绕 **用例编写耗时、多接口链式依赖难维护、失败排查成本高** 三大核心痛点，打通 **多格式接口文档契约导入（OpenAPI YAML/JSON、Postman、cURL）→ 白盒试跑 / 受控并发批量 AI 生成三类结构化用例 → 链式变量传递、单步带依赖调试与多协议多维断言 → 异步任务调度、报告重跑与 Diff → AI 根因诊断缓存与自愈 → Docker 一键上云与 CI/CD Webhook 联动** 全链路闭环。

---

## 核心特性

- **纯 Python 可测执行引擎（`backend/app/engine/`）**：与 FastAPI / SQLAlchemy 彻底解耦（含架构红线自动守卫单测），配备 **95 条 `pytest` 单元测试**（零警告，含 `httpx.MockTransport` 零网络链式/多协议/并发与 Webhook 门禁单测）：
  - **两层变量上下文、13 个内置动态函数与请求回显变量**：支持 `runtime_vars > suite_vars > env_vars` 优先级、纯占位符保留原数据类型（`int`/`bool`/`list`/`dict`）、断言动态期望值渲染，以及零 `eval` 白名单动态函数（`{{$random_email}}`、`{{$uuid_short}}`、`{{$timestamp}}`、`{{$random_int}}`、`{{$hmac_sha256(secret, msg)}}` 等）；执行单条用例断言时自动瞬态注入 `{{_req_<field>}}` 请求回显变量（不污染共享上下文），同时支持用例级 `path_params` 局部覆写路径占位符（边界/越权用例传 `{"id": 99999999}` 不影响上游真实变量），彻底解决注册/创建接口重复回归 409 冲突与动态值回显断言难题。
  - **多协议请求体与环境级执行控制**：完整支持 `json`（JSON 对象 `{}` 与顶层数组 `[]`）、`form`（`application/x-www-form-urlencoded`）、`multipart`（字段与文件上传，自动生成 boundary）及 `raw`（纯文本/XML）四类请求体；支持环境级 `default_headers`（单用例大小写不敏感覆盖）、自定义超时（1~120s）与 `verify_ssl` 开关（适配内网自签名 HTTPS）。
  - **多源变量提取器**：支持 `body`（JSONPath）、`header`（大小写不敏感）、`cookie`（直接解析 `Set-Cookie`，解决局域网明文 HTTP 下带 `Secure` 标记的 Cookie 鉴权难题）与 `status_code`。
  - **多维度严格断言器（6 维度 × 12 操作符）**：支持 `status_code` / `jsonpath` / `header` / `cookie` / `json_schema` / `response_time` 与 `eq`/`neq`/`contains`/`exists`/`in`/`regex`/`lt`/`gt`/`length_eq`/`length_gt`/`length_lt`/`schema`，规避 Python `True == 1`、`True in [1, 2]` 与空串误判。
  - **测试套件隔离并发、变量血缘 DAG 分析与带依赖即时试跑**：支持多测试套件受控线程池并发（套件内串行保依赖，套件间上下文与连接池彻底隔离）；内置纯 Python 静态血缘扫描（`lineage.py`）、Kahn 稳定拓扑排序与上游依赖链递归解析，既能在入库前（`preview-lineage` 零落库预检）与执行前自动暴露断链/倒置/循环依赖并一键重排，也能在用例编辑抽屉内**同步即时试跑未保存草稿（自动先跑前置登录/提取依赖，且不污染正式报告）**。
  - **双防线敏感信息脱敏（`sanitizer.py`）**：真实请求与运行时上下文保持明文，落库快照（`request_snapshot`/`response_body`/`extracted_vars`）与外发大模型/JUnit XML 前强制脱敏，同时保留 `Bearer` 方案名、`Set-Cookie` 安全属性以及**未渲染的 `{{token}}` / `SESSION_ID={{session_id}}` 占位符**（防止断链被掩盖为 `Bearer ***`）；环境变量中的 `password`/`token`/`secret`/`api_key` 等敏感键对 `viewer` 访客在服务端强制脱敏，管理端列表默认掩码展示并支持按需切换明文。
- **全格式接口文档契约导入、cURL 导入、标签分组、批量管理与变更 Diff**：
  - 自动识别 **OpenAPI 3.0/3.1（YAML / JSON）**、**Swagger 2.0（YAML / JSON）** 与 **Postman Collection v2.1（JSON）**，支持 **拖拽上传文件 / 粘贴文本 / 远程 URL** 三种入口；另内置纯 Python **cURL 解析器（`curl_parser.py`）**，支持直接粘贴浏览器 DevTools / Postman 的 cURL 命令一键导入接口并生成可执行正向用例。
  - 完整提取 AI 友好契约（`$ref` 防环展开、`servers`/`basePath`、`securitySchemes`、`responses`、字段校验约束与 `tags`/目录分组），接口列表聚合展示关联用例数并支持按分组筛选、下钻及**批量删除（单事务级联清理关联用例与套件绑定）**；导入前支持只读 **OpenAPI 变更 Diff 预览**，精准标出新增、破坏性变更、废弃接口及其受影响的存量用例。
- **数据驱动的可控 AI 测试能力（兼容阿里云百炼 / DeepSeek / OpenAI / OneAPI / Ollama）**：
  - **自动动态拉取可用模型列表**：根据 `.env` 中的 `LLM_BASE_URL` 与 `LLM_API_KEY` 自动请求 OpenAI 兼容 `/models` 接口动态获取可用对话模型（内置 5 分钟内存 TTL 缓存、自动过滤 `embedding`/`rerank`/`tts`/`whisper`/`dall-e` 等非对话模型、SSRF 校验与上游不支持时的 `.env` 优雅降级），前端支持查看来源状态与一键刷新模型列表。
  - **结构化强校验、真实探针反查与自修复重试**：Prompt 枚举与防幻觉红线 + JSON Mode + Pydantic 强校验 + **真实 2xx 探针反查提取规则/结构断言** + 错因回传重试（最多 2 次）+ Human-in-the-loop 人工勾选入库。
  - **4 层 RESTful 白盒链式批量生成与入库前血缘预检**：自动注入项目级 AI 规范、`available_env_vars`（仅键名）、`project_path_vars`、`project_required_vars` 与 `existing_produced_vars`；批量抽屉按 **`T0 鉴权` → `T1 创建/列表` → `T2 详改/刷新` → `T3 清理`** 分层推进，依托服务端 15 分钟 TTL 内存接力会话隔离流转真实 Token/ID（绝不外泄给前端与外部 LLM），非登录 `POST` 自动随机化唯一字段、默认跳过 `DELETE`/登出破坏性试跑，生成完毕自动执行入库前血缘体检并展示断链横幅。
  - **单用例诊断 + 任务级失败聚类总结 + 防骗绿 AI 自愈 Patch**：支持失败日志确定性聚类（自动识别登录失败引发的 401 级联失败）并缓存任务级 AI 总结；AI 自愈补丁内置 Pydantic 硬护栏（严禁把断言改成 `status_code eq 5xx` 掩盖后端 Bug），支持人工确认后**一键应用补丁并立即重跑失败用例**。
- **平台治理、完整排障闭环、定时巡检与安全底座**：
  - **异步调度、启动自愈、定时巡检与 CI/CD 质量门禁闭环**：`BackgroundTasks` 内部独立 `SessionLocal()` 严守会话隔离；服务重启自动恢复僵尸任务；内置轻量 **APScheduler 定时巡检**（支持 5 段 Cron，最近状态一键直达报告）与 **飞书/钉钉/通用 Webhook 告警推送**；提供全套基于 `X-Webhook-Token` 常量时间鉴权的 CI/CD 门禁接口（支持指定 `suite_ids` 冒烟/全量触发 `POST /api/webhook/trigger/{project_id}`、轻量状态轮询 `GET /api/webhook/tasks/{task_id}` 与标准 JUnit XML 导出 `GET /api/webhook/tasks/{task_id}/junit.xml`），即使全站开启 JWT 鉴权也能与外部被测业务仓库无缝实现「自动部署 → 健康检查 → 回归门禁 → 报告归档」闭环。
  - **质量效能大盘与研发协同闭环**：6 大 B 端工作台（Vue 3 + Element Plus），内置接口覆盖率/通过率趋势/慢接口 P95 排行大盘（未覆盖接口一键下钻 AI 生成）、历史报告 Diff 对比、报告页**一键重跑全部 / 仅重跑失败 / 删除报告 / 跳回编辑原用例 / 复制多协议脱敏 `cURL`**，以及用例一键克隆、启停开关、`Path Params` 编辑、JSON 格式化、环境复制与强类型变量配置。
  - **安全治理与数据库迁移**：内置纯标准库 PBKDF2 + HS256 **JWT 登录、三级 RBAC 与前端只读态感知**（`admin`/`qa`/`viewer` 只读访客自动锁定写按钮并展示只读横幅）、**`ALLOW_PUBLIC_REGISTER` 公网注册开关**、AI 接口滑动窗口限流、全出站 **SSRF 防护**（强拦 AWS/GCP/阿里云元数据地址）以及 **Alembic 数据库迁移（已演进至 `0003_case_path_params`）**（支持 SQLite 批处理与 MySQL 8.0，并自带启动幂等补列兼容旧库）。
- **一键初始化内置演示空间与低配云端部署**：
  - 内置 `/api/mock-target/` 演示靶场，并支持在空项目页点击**「一键初始化靶场演示项目」**自动配好环境、3 个靶场接口、4 条链式用例与演示套件，10 秒即可开箱体验完整闭环；Docker Compose 默认编排 `backend (512m)` + `frontend/Nginx (128m)` 与 SQLite 挂载卷持久化（2核2G 云服务器常驻内存 <200MB），另附 `docker-compose.mysql.yml` 一键切换 MySQL 8.0。

---

## 系统架构

```mermaid
flowchart LR
    User["浏览器 / CI 流水线"] --> Nginx["Nginx 反向代理 (:80)<br/>静态托管 + /api/ 120s 超时代理"]
    Nginx --> Vue["Vue 3 + Element Plus<br/>6 大工作台（大盘/项目脱敏/接口cURL&Diff/同步试跑&血缘/报告重跑/巡检）"]
    Nginx --> MW["FastAPI 安全中间件 (:8000)<br/>JWT/RBAC + 注册开关 + AI 限流 + SSRF 校验"]
    MW --> API["FastAPI 路由层 (72 接口)<br/>CRUD / 多格式&cURL导入 / 血缘预检 / 同步调试 / 报告重跑 / 套件 / 演示初始化 / JUnit / Webhook 门禁"]

    API --> BgTask["BackgroundTasks + APScheduler<br/>独立 SessionLocal() + 僵尸任务自愈 + 飞书/钉钉告警"]
    BgTask --> Engine["纯 Python 执行引擎 (app/engine/)<br/>Context&回显&动态函数 → 多协议Executor&PathParams → Extractor → 6维Assertion → Sanitizer → Lineage DAG / cURL解析"]
    API --> Engine
    Engine --> Target["真实被测服务 / 内置靶场<br/>/api/mock-target/*"]

    API --> AISvc["AI 服务层 (OpenAI 兼容 SDK)<br/>/models动态发现 + 服务端白盒接力会话 + 探针反查自愈 + 失败聚类总结 + 防骗绿Patch"]
    AISvc --> LLM["阿里云百炼 / DeepSeek / OpenAI / Ollama"]

    API --> DB[("SQLite / MySQL 8.0<br/>10 张核心表 · Alembic 0003 迁移")]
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

# 2. 运行全部后端单元测试（95 条，零警告，无需外部数据库与外网）
PYTHONPATH=backend pytest -W error backend/tests/ -v

# 2B. 可选：使用 Alembic 执行数据库迁移
cd backend && alembic upgrade head && cd ..

# 3. 前端启动（新开终端）
cd frontend
npm install
npm run dev
# 访问 http://127.0.0.1:5173
```

### 10 秒内置靶场全链路体验

- **极速体验（推荐）**：打开前端首页或「项目与环境」页，点击**「一键初始化靶场演示项目」**，系统自动创建带 AI 规范的演示项目、`local-mock` 环境、3 个靶场接口、4 条链式用例与演示套件；直接前往「用例编排」体验**编辑抽屉同步试跑（自动先跑前置登录）**、**血缘检查**与**运行全部**，在「测试报告」体验**仅重跑失败 / 一键跳回编辑 / 复制 cURL / AI 根因诊断与自愈**。
- **自定义导入体验**：
  1. **项目与环境**：新建项目并填写「AI 规范/描述」，创建环境（支持变量类型选择、敏感值掩码、默认请求头、超时与 SSL 开关）。
  2. **接口管理**：点击「导入文档」（OpenAPI/Swagger/Postman，支持变更 Diff 预览）或「导入 cURL」一键录入接口；点击「AI 生成用例」自动从 `LLM_BASE_URL/models` 拉取模型并可先「试跑一次」，审核勾选后批量入库。
  3. **用例编排**：支持启停开关、一键克隆、多协议 Body（JSON 对象/数组、Form、Multipart、Raw）及变量函数速查，点击「运行全部」或「测试套件并发运行」。
  4. **测试报告**：自动轮询至完成，展开对比请求快照与断言明细，支持一键重跑、历史报告 Diff 对比与 AI 根因诊断缓存。

### CI/CD 质量门禁联动（被测业务仓库部署后自动回归）

平台内置零外部依赖的门禁脚本 [deploy/ci-quality-gate.sh](./deploy/ci-quality-gate.sh) 与跨仓库 GitHub Actions 流水线模板 [deploy/paw-planet-deploy-and-test.yml.example](./deploy/paw-planet-deploy-and-test.yml.example)，支持被测业务项目在 `git push main` 后自动完成 **「SSH 更新部署 → 等待健康检查就绪 → Webhook 触发回归（支持按 `suite_ids` 跑冒烟套件）→ 轮询状态 → 拉取并归档 JUnit XML → 存在失败用例则阻断 CI 标红」** 全闭环。

本地或 CI 中可直接执行门禁脚本验证：

```bash
TEST_PLATFORM_URL="https://你的测试平台域名" \
TEST_PROJECT_ID=2 \
TEST_ENV_ID=2 \
WEBHOOK_TOKEN="你的WEBHOOK_TOKEN" \
TARGET_HEALTH_URL="https://被测业务域名/api/v1/health" \
./deploy/ci-quality-gate.sh
# 可选：指定 TEST_SUITE_IDS="1,2" 仅执行冒烟/核心回归套件
```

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

7. **Multipart 文件上传手写 `Content-Type: multipart/form-data` 导致服务端无法解析**
   - **根因**：从抓包或接口文档导入的请求头中常带有 `Content-Type: multipart/form-data`（不含 `boundary`），传给 `httpx` 的 `files=` 参数时会覆盖客户端自动生成的带边界符请求头，导致服务端解析表单字段失败。
   - **解决**：在执行引擎 `_prepare_request_body()` 中自动检测并剥离手写的 `multipart/form-data` 请求头，交由 `httpx` 自动生成完整 `multipart/form-data; boundary=...`；同时按字段值结构区分普通表单域 `(None, value)` 与文件对象 `(filename, bytes, content_type)`，并补充零网络单测。

8. **SQLite 与 MySQL 8.0 在 Alembic 迁移及旧库增量补列中的方言冲突**
   - **根因**：SQLite 允许 `JSON` 列带 `DEFAULT '{}'` 但对 `ALTER TABLE DROP COLUMN` 需批处理；而 MySQL 8.0 严格禁止 `JSON` 列声明 SQL 字面量 `DEFAULT`，直接执行会报 `JSON column can't have a default value`。
   - **解决**：Alembic 迁移（`0002_v3_usability`）统一使用 `op.batch_alter_table()` 并按数据库方言（`dialect.name == "sqlite"`）分支处理——MySQL 侧先新增可空 `JSON` 列再执行 `UPDATE ... WHERE col IS NULL` 回填历史数据；同步升级 `ensure_schema_updates()` 幂等补列，并编写单测分别验证“0001 旧库平滑升级”和“全新库 `upgrade head -> downgrade -> upgrade head`”。

9. **脱敏防线的两类边界坑：正则误伤元信息字段与访客接口明文泄露环境变量**
   - **现象**：简单关键词正则容易把 `token_type`、`set_cookie_names`、`token_expires_at` 等非敏感元信息误打码；同时开启 `viewer` 只读访客模式后，`GET /api/projects/{pid}/envs` 仍原样返回环境变量，访客可通过页面或浏览器 DevTools 直接看到明文 `password`/`api_key`。
   - **解决**：`sanitizer.py` 改用“非字母数字 + camelCase 分词 + 元信息尾词白名单（`_NON_SECRET_SUFFIX_WORDS`）”精确判定敏感键，并保留 `Bearer` 方案名与 `Set-Cookie` 安全属性；在环境路由层对 `viewer` 角色实施**服务端强制脱敏**，管理端列表默认掩码展示并支持按需明文切换。

10. **动态拉取 `/models` 的跨厂商格式差异、非对话模型噪声与 `pytest` 收集警告治理**
    - **现象**：自动请求 `LLM_BASE_URL/models` 时，OpenAI/百炼/SiliconFlow 会混入大量 `embedding`/`rerank`/`tts`/`whisper`/`dall-e` 等非对话模型，Ollama 返回 `{"models": [{"name": ...}]}` 而非标准 `data[].id`，部分私有中转站禁用 `/models`（404）或高延迟阻塞前端抽屉；此外在测试文件中直接 `from app.models.test_case import TestCase` 会触发 `PytestCollectionWarning`（因类名以 `Test` 开头且含 `__init__`）。
    - **解决**：`fetch_remote_models()` 统一兼容多种响应结构，加入非对话模型关键词过滤（含全过滤兜底避免误杀私有模型）、键绑定 `(base_url, key_sha256_prefix)` 的 5 分钟线程安全 TTL 缓存、`5s` 短超时 + SSRF 校验以及失败无感降级回 `.env` 配置；测试文件规范导入方式并在验证时强制启用 `pytest -W error`，确保全量单测零警告通过。

11. **嵌套 JSONPath 幻觉拍平（`$.data.refresh_token` vs `$.data.tokens.refresh_token`）与契约偏差自愈**
    - **现象**：真实登录接口返回 `{"data": {"tokens": {"access_token": "...", "refresh_token": "..."}}}`，AI 却生成了拍平路径断言 `$.data.refresh_token exists: true` 导致执行失败；另外当后端文档与真实实现存在状态码/报错字段偏差时，仅凭静态文档批量生成的用例命中率低。
    - **解决**：在 `ai_service.py` 中引入 `_verify_generated_cases_against_probe()` **真实 2xx 探针反查自愈机制**——大模型输出通过 Pydantic 校验后，服务端立即用真实 2xx 探针响应执行正向用例的全部 `extractors`、`status_code` 及结构 `exists: true` 断言，凡未命中者将精确失配原因回传 LLM 自动重试修正；若重试耗尽仍不匹配，则降级保留用例并通过 `extractor_warnings` 在前端显式标黄提醒人工核对。

12. **批量 AI 逐接口孤立生成导致的 401 级联雪崩、幻觉响应头与 `Bearer ***` 脱敏误导（真实 30 用例 JUnit 复盘）**
    - **现象**：对真实后端批量生成 30 条用例后，首轮回归失败 12 条：其中 8 条源于未提取 `token`/`refresh_token` 引发的下游 401 级联失败，1 条源于臆造 `X-Content-Type-Options` 响应头及对不存在 Header 误用 `operator: "neq"`，1 条源于对 4xx 中文报错文案写死 `$.message eq`；更隐蔽的是，日志脱敏将未渲染的 `Bearer {{token}}` 错打码为 `Bearer ***`，掩盖了断链真相。
    - **解决**：形成系统化链式治理闭环——① `sanitizer.py` 原样保留未渲染的 `{{token}}` / `Bearer {{token}}` / `SESSION_ID={{session_id}}` 占位符，让断链在报告与 cURL 中一眼暴露（真实密钥依然严格脱敏）；② 批量抽屉升级为 **4 层 RESTful 分层链式生成**（`T0 鉴权` → `T1 创建/列表` → `T2 详改/刷新` → `T3 清理`），全项目聚合 `project_required_vars` 与 `existing_produced_vars` 强制跨接口变量名逐字对齐；③ 服务端新增 15 分钟 TTL 内存接力会话（`_BATCH_RELAY_SESSIONS`），真实 Token/ID 仅在服务端内存接力试跑（默认跳过 `DELETE`/登出试跑），绝不经过前端与大模型；④ 新增 `POST /api/projects/{pid}/cases/preview-lineage` 入库前零落库血缘预检横幅；⑤ 强化 Prompt 禁止臆造未声明 Header、规定校验缺失头必须用 `exists: false`、严禁对 4xx/5xx 文案写死 `eq`/`contains`。

13. **参数化路径（`/posts/{{id}}`）边界/越权用例无法局部覆写导致裸传 `{{id}}` 或污染上下文**
    - **现象**：接口路径包含 `{{id}}` 时，正向用例依赖上游提取的真实 ID，但边界用例（非法 ID `"invalid_id"`）与安全越权用例（不存在 ID `99999999`）缺乏单用例级路径覆写能力，导致直接发出 `/posts/%7B%7Bid%7D%7D` 触发非预期报错，或不得不篡改全局上下文污染后续用例。
    - **解决**：在 `TestCase` 模型与 Schema 中新增 `path_params` JSON 字段（配套 Alembic `0003_case_path_params` 迁移与 `ensure_schema_updates` 幂等补列）；`CaseExecutor` 渲染路径时构造局部作用域 `{**ctx, **path_params}` 绝不污染共享上下文；`lineage.py` 自动豁免已被 `path_params` 局部覆写的路径参数；前端用例编辑抽屉同步提供 `Path Params` 编辑器并贯穿执行、并发套件、单步调试与克隆全链路。

14. **注册/创建类 `POST` 接口重复回归撞唯一索引（400/409）与动态随机入参无法回显断言**
    - **现象**：`POST /auth/register`、`POST /users`、`POST /orgs` 等含唯一性约束（`email`/`phone`/`username`/`slug`）的接口，首次跑通后第 2/3 次回归或反复白盒试跑就会撞 400/409；若改用 `{{$random_email}}` 动态函数，又无法在断言 `expected` 中再次引用 `{{$random_email}}`（每次渲染都会生成新邮箱导致必败）。
    - **解决**：打通“白盒试跑 + 执行回显 + Prompt 约束”三层防冲突方案——① 白盒探针针对非登录 `POST` 自动将静态 `email`/`phone`/`username` 示例替换为动态唯一值，对登录/刷新接口自动绑定环境变量及接力会话值；② Prompt 强制所有非登录 `POST` 创建/注册用例的唯一字段使用引擎内置动态函数；③ `CaseExecutor` 在单用例断言阶段瞬态注入本次渲染后的请求顶层字段 `{{_req_<field>}}`（不污染共享上下文，且血缘分析自动忽略），支持 `$.data.email eq "{{_req_email}}"` 精准回显校验，确保重复回归 100 次零冲突。

15. **全站 JWT 下跨仓库 CI/CD 质量门禁鉴权断层、低配服务器构建卡顿与同机 SSRF 治理**
    - **现象**：开启 `AUTH_ENABLED=true` 上云后，被测业务仓库的 GitHub Actions 仅持 `X-Webhook-Token` 只能调用 `/api/webhook/trigger/{project_id}` 触发任务，无法访问受 JWT 保护的 `/api/tasks/{task_id}` 轮询状态和导出 JUnit XML，导致只能“发后即忘”而无法做红绿灯质量门禁；同时在 2核2G 云服务器同机部署时，全量 `docker compose up -d --build` 易因 `vite build` 内存紧张耗时过长，且被测环境若填内网 IP 会触发 `SSRF_BLOCK_PRIVATE_IPS` 拦截。
    - **解决**：① 在 `webhook.py` 抽取 `verify_webhook_token` 公共依赖，新增免 JWT 的 `GET /api/webhook/tasks/{task_id}`（返回轻量 `ExecutionTaskSummary`）与 `GET /api/webhook/tasks/{task_id}/junit.xml`，并让触发接口支持可选 `suite_ids` 冒烟套件回归，补充 `test_webhook_ci.py` 覆全场景；② 沉淀零依赖门禁脚本 `deploy/ci-quality-gate.sh` 与跨仓库模板 `deploy/paw-planet-deploy-and-test.yml.example`（部署后先探测 `/health` 就绪再触发回归，避免测到旧版本或未就绪容器）；③ 同机部署统一走公网 HTTPS 域名规避内网 SSRF，仅改后端时用 `docker compose up -d --build backend` 实现秒级热更新。

---

## 项目文档导航

- [SPEC.md](./SPEC.md)：完整核心技术方案（目录规范、表结构、引擎与 AI 设计、API 契约）
- [ROADMAP.md](./ROADMAP.md)：分步开发路线图与验收/面试复盘清单（V1.0 阶段 0~5、V2.0 阶段 6~8 与 V3.0 阶段 9 已全部完成）
- [deploy/DEPLOY_SSL.md](./deploy/DEPLOY_SSL.md)：云服务器 2核2G 生产部署、宿主机 Nginx 反代与 Let's Encrypt 免费 HTTPS/SSL 自动续期指南
- [deploy/ci-quality-gate.sh](./deploy/ci-quality-gate.sh) & [deploy/paw-planet-deploy-and-test.yml.example](./deploy/paw-planet-deploy-and-test.yml.example)：跨仓库 CI/CD 质量门禁脚本与 GitHub Actions 自动部署+回归流水线模板
- [AGENTS.md](./AGENTS.md)：AI 导师带教协作规则与技术红线
