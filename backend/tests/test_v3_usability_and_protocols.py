import json
from pathlib import Path

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import Base, ensure_schema_updates, get_db
from app.engine.context import RuntimeContext
from app.engine.curl_parser import parse_curl_command
from app.engine.executor import CaseExecutor, CaseSpec
from app.engine.lineage import CaseLineageInput, resolve_upstream_dependency_chain
from app.engine.sanitizer import find_sensitive_keys, sanitize_env_variables
from app.main import app
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.execution import ExecutionLog, ExecutionTask
from app.models.project import Project
from app.services.runner_service import create_execution_task, execute_case_debug_sync
from app.services.swagger_parser import parse_api_document


def _create_isolated_db():
    mem_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=mem_engine)
    SessionCls = sessionmaker(bind=mem_engine, autoflush=False, autocommit=False)
    return mem_engine, SessionCls


def test_executor_body_types_json_array_form_multipart_raw_and_default_headers() -> None:
    """验证纯 Python 执行引擎支持 JSON 数组、Form 表单、Multipart 上传、Raw 文本及环境默认请求头覆盖。"""
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            {
                "path": request.url.path,
                "content_type": request.headers.get("content-type", ""),
                "tenant": request.headers.get("x-tenant"),
                "override": request.headers.get("x-override"),
                "body": request.content.decode("utf-8", errors="ignore"),
            }
        )
        return httpx.Response(status_code=200, json={"ok": True})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        ctx = RuntimeContext({"tenant": "t-01", "username": "alice"})
        executor = CaseExecutor(
            base_url="http://mock.local",
            context=ctx,
            client=client,
            default_headers={"X-Tenant": "{{tenant}}", "X-Override": "from-env"},
        )

        results = executor.run_suite(
            [
                CaseSpec(
                    case_id=1,
                    case_name="JSON 数组批量创建",
                    method="POST",
                    path="/api/batch",
                    headers={"x-override": "from-case"},
                    body_type="json",
                    body=[{"name": "{{username}}"}, {"name": "bob"}],
                    assertions=[{"type": "status_code", "operator": "eq", "expected": 200}],
                ),
                CaseSpec(
                    case_id=2,
                    case_name="Form 表单登录",
                    method="POST",
                    path="/oauth/token",
                    body_type="form",
                    body={"grant_type": "password", "username": "{{username}}"},
                    assertions=[{"type": "status_code", "operator": "eq", "expected": 200}],
                ),
                CaseSpec(
                    case_id=3,
                    case_name="Multipart 文件上传",
                    method="POST",
                    path="/api/upload",
                    headers={"Content-Type": "multipart/form-data"},
                    body_type="multipart",
                    body={
                        "owner": "{{username}}",
                        "file": {
                            "filename": "hello.txt",
                            "content": "hi-multipart",
                            "content_type": "text/plain",
                        },
                    },
                    assertions=[{"type": "status_code", "operator": "eq", "expected": 200}],
                ),
                CaseSpec(
                    case_id=4,
                    case_name="Raw XML 提交",
                    method="POST",
                    path="/api/xml",
                    headers={"Content-Type": "application/xml"},
                    body_type="raw",
                    body="<user>{{username}}</user>",
                    assertions=[{"type": "status_code", "operator": "eq", "expected": 200}],
                ),
            ]
        )

    assert all(r.status == "passed" for r in results)
    assert seen[0]["tenant"] == "t-01"
    assert seen[0]["override"] == "from-case"
    assert json.loads(seen[0]["body"]) == [{"name": "alice"}, {"name": "bob"}]

    assert "application/x-www-form-urlencoded" in seen[1]["content_type"]
    assert "grant_type=password" in seen[1]["body"] and "username=alice" in seen[1]["body"]

    assert "multipart/form-data; boundary=" in seen[2]["content_type"]
    assert "hello.txt" in seen[2]["body"] and "hi-multipart" in seen[2]["body"]

    assert seen[3]["body"] == "<user>alice</user>"


def test_curl_parser_handles_json_form_multipart_cookies_and_basic_auth() -> None:
    """验证纯 Python cURL 解析器支持多行 JSON、Form、Multipart、Cookie、Basic Auth 与 -G 参数。"""
    json_curl = """curl 'https://api.demo.io/v1/orders?page=2&tag=vip' \\
      -X POST \\
      -H 'Authorization: Bearer tok123' \\
      -H 'Content-Type: application/json' \\
      -b 'SESSION_ID=abc' \\
      --data-raw '[{"sku": "A1", "qty": 2}]' \\
      --compressed"""
    parsed_json = parse_curl_command(json_curl)
    assert parsed_json.method == "POST"
    assert parsed_json.base_url == "https://api.demo.io"
    assert parsed_json.path == "/v1/orders"
    assert parsed_json.params == {"page": "2", "tag": "vip"}
    assert parsed_json.headers["Authorization"] == "Bearer tok123"
    assert parsed_json.headers["Cookie"] == "SESSION_ID=abc"
    assert parsed_json.body_type == "json"
    assert parsed_json.body == [{"sku": "A1", "qty": 2}]

    form_curl = (
        "curl -u admin:pass123 -d 'grant_type=client_credentials&scope=read' "
        "https://auth.demo.io/oauth/token"
    )
    parsed_form = parse_curl_command(form_curl)
    assert parsed_form.method == "POST"
    assert parsed_form.body_type == "form"
    assert parsed_form.body == {"grant_type": "client_credentials", "scope": "read"}
    assert parsed_form.headers["Authorization"].startswith("Basic ")

    mp_curl = "curl -F 'title=report' -F 'file=@/tmp/a.csv' https://api.demo.io/upload"
    parsed_mp = parse_curl_command(mp_curl)
    assert parsed_mp.method == "POST"
    assert parsed_mp.body_type == "multipart"
    assert parsed_mp.body["title"] == "report"
    assert parsed_mp.body["file"]["filename"] == "a.csv"

    get_curl = "curl -G -d 'q=phone' https://api.demo.io/search"
    parsed_get = parse_curl_command(get_curl)
    assert parsed_get.method == "GET"
    assert parsed_get.params == {"q": "phone"}

    with pytest.raises(ValueError):
        parse_curl_command("curl -H 'X-Only: 1'")


def test_lineage_upstream_dependency_chain_resolution_and_cycle_guard() -> None:
    """验证变量血缘前置依赖链解析（多跳依赖 + 环境变量短路 + 防环）。"""
    c_login = CaseLineageInput(
        case_id=1,
        case_name="登录",
        order_index=10,
        path="/login",
        body={"username": "{{username}}"},
        extractors=[{"var_name": "token", "source": "body", "expression": "$.token"}],
    )
    c_create = CaseLineageInput(
        case_id=2,
        case_name="创建订单",
        order_index=20,
        path="/orders",
        headers={"Authorization": "Bearer {{token}}"},
        extractors=[{"var_name": "order_id", "source": "body", "expression": "$.id"}],
    )
    c_unused = CaseLineageInput(
        case_id=3,
        case_name="无关用例",
        order_index=5,
        path="/ping",
    )
    target = CaseLineageInput(
        case_id=-1,
        case_name="查订单草稿",
        order_index=999,
        path="/orders/{{order_id}}",
        headers={"Authorization": "Bearer {{token}}"},
    )

    deps = resolve_upstream_dependency_chain(
        target_case=target,
        candidate_cases=[c_unused, c_create, c_login],
        env_var_names={"username"},
    )
    assert deps == [1, 2]

    # 循环依赖不死循环
    cyc_a = CaseLineageInput(
        case_id=10,
        case_name="A",
        order_index=10,
        headers={"X-B": "{{b}}"},
        extractors=[{"var_name": "a", "source": "body", "expression": "$.a"}],
    )
    cyc_b = CaseLineageInput(
        case_id=11,
        case_name="B",
        order_index=20,
        headers={"X-A": "{{a}}"},
        extractors=[{"var_name": "b", "source": "body", "expression": "$.b"}],
    )
    cyc_target = CaseLineageInput(case_id=12, case_name="T", order_index=30, headers={"X-A": "{{a}}"})
    cyc_deps = resolve_upstream_dependency_chain(cyc_target, [cyc_a, cyc_b], env_var_names=set())
    assert set(cyc_deps) == {10, 11}


def test_sanitizer_env_variable_helpers() -> None:
    """验证环境变量敏感键识别与脱敏。"""
    raw = {"username": "tester01", "password": "secret-password", "api_key": "sk-1234567890", "order_id": 1001}
    assert find_sensitive_keys(raw) == ["password", "api_key"]
    masked = sanitize_env_variables(raw)
    assert masked["username"] == "tester01"
    assert masked["order_id"] == 1001
    assert masked["password"] == "***"
    assert masked["api_key"] == "***"


def test_v3_end_to_end_usability_security_and_protocol_apis(monkeypatch: pytest.MonkeyPatch) -> None:
    """端到端测试：演示初始化、cURL 导入与标签统计、克隆/启停、同步带依赖试跑、重跑与删报告、环境脱敏与注册开关。"""
    mem_engine, TestSession = _create_isolated_db()
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "auth_guest_demo_enabled", True)
    monkeypatch.setattr(settings, "allow_public_register", False)
    monkeypatch.setattr(settings, "jwt_secret_key", "v3_test_jwt_secret_key_for_ci")

    def _override_get_db():
        s = TestSession()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        client = TestClient(app)

        # 1. 注册开关测试：首个用户可初始化为 admin，关闭公开注册后匿名注册被 403，admin 可代建 qa
        assert client.get("/api/auth/status").json()["allow_public_register"] is False
        reg_admin = client.post("/api/auth/register", json={"username": "root_admin", "password": "Password123"})
        assert reg_admin.status_code == 201
        assert reg_admin.json()["user"]["role"] == "admin"
        admin_headers = {"Authorization": f"Bearer {reg_admin.json()['access_token']}"}

        blocked_reg = client.post("/api/auth/register", json={"username": "stranger", "password": "Password123"})
        assert blocked_reg.status_code == 403

        admin_created_qa = client.post(
            "/api/auth/register",
            headers=admin_headers,
            json={"username": "qa_member", "password": "Password123"},
        )
        assert admin_created_qa.status_code == 201
        assert admin_created_qa.json()["user"]["role"] == "qa"

        guest_token = client.post("/api/auth/guest").json()["access_token"]
        guest_headers = {"Authorization": f"Bearer {guest_token}"}

        # 2. 一键初始化靶场演示项目（幂等）
        demo1 = client.post("/api/projects/init-demo", headers=admin_headers)
        assert demo1.status_code == 201
        d1 = demo1.json()
        assert d1["reused_existing"] is False
        assert d1["endpoint_count"] == 3 and d1["case_count"] == 4
        pid = d1["project"]["id"]
        env_id = d1["env_id"]

        demo2 = client.post("/api/projects/init-demo", headers=admin_headers)
        assert demo2.status_code == 201 and demo2.json()["reused_existing"] is True

        # 3. 环境变量敏感值：viewer 服务端强制脱敏，admin 可见原文 + masked_keys；支持复制环境
        viewer_envs = client.get(f"/api/projects/{pid}/envs", headers=guest_headers).json()
        assert viewer_envs[0]["variables"]["password"] == "***"
        assert viewer_envs[0]["variables"]["username"] == "tester01"
        assert "password" in viewer_envs[0]["masked_keys"]

        admin_envs = client.get(f"/api/projects/{pid}/envs", headers=admin_headers).json()
        assert admin_envs[0]["variables"]["password"] == "123456"
        assert admin_envs[0]["variables"]["order_id"] == 1001

        cloned_env = client.post(f"/api/projects/{pid}/envs/{env_id}/clone", headers=admin_headers)
        assert cloned_env.status_code == 201
        assert cloned_env.json()["name"].endswith("-copy")
        assert cloned_env.json()["timeout_seconds"] == 10.0

        # 4. cURL 导入 + 接口列表返回 tags 与 case_count
        curl_resp = client.post(
            f"/api/projects/{pid}/endpoints/import-curl",
            headers=admin_headers,
            json={
                "curl_command": "curl -X POST 'http://127.0.0.1:8000/api/form-submit' -d 'a=1&b=2'",
                "name": "表单提交接口",
                "tags": ["FormDemo"],
                "create_case": True,
            },
        )
        assert curl_resp.status_code == 201
        cj = curl_resp.json()
        assert cj["detected_body_type"] == "form"
        assert cj["created_case_id"] is not None
        assert cj["endpoint"]["tags"] == ["FormDemo"]
        assert cj["endpoint"]["case_count"] == 1

        eps = client.get(f"/api/projects/{pid}/endpoints", headers=admin_headers).json()
        login_ep = next(e for e in eps if e["path"] == "/api/mock-target/login")
        assert "Auth" in login_ep["tags"]
        assert login_ep["case_count"] == 1

        # 5. 用例克隆、启停控制 & 内置动态函数清单接口
        cases = client.get(f"/api/projects/{pid}/cases", headers=admin_headers).json()
        first_case = cases[0]
        cloned_case_resp = client.post(f"/api/cases/{first_case['id']}/clone", headers=admin_headers)
        assert cloned_case_resp.status_code == 201
        cloned_cid = cloned_case_resp.json()["id"]
        assert "(副本)" in cloned_case_resp.json()["name"]

        # 停用克隆用例，确认全量 create_execution_task 自动跳过停用用例
        upd = client.put(f"/api/cases/{cloned_cid}", headers=admin_headers, json={"enabled": False})
        assert upd.status_code == 200 and upd.json()["enabled"] is False
        with TestSession() as db:
            _, ordered_ids = create_execution_task(db, pid, env_id, case_ids=None)
            assert cloned_cid not in ordered_ids

        fns = client.get("/api/engine/functions", headers=guest_headers).json()
        assert len(fns) == 13
        assert any(item["name"] == "hmac_sha256" for item in fns)

        # 6. 同步带前置依赖试跑（用 MockTransport 零网络验证登录 -> 查订单链，且不写入 execution_tasks）
        order_ep = next(e for e in eps if "/orders/" in e["path"])

        def mock_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/mock-target/login":
                return httpx.Response(
                    200,
                    headers={"X-Trace-Id": "tr-1"},
                    json={"code": 0, "data": {"access_token": "tok-live", "user_id": 1001}},
                )
            if request.url.path == "/api/mock-target/orders/1001":
                if request.headers.get("Authorization") == "Bearer tok-live":
                    return httpx.Response(200, json={"code": 0, "data": {"owner_id": 1001}})
                return httpx.Response(401, json={"code": 4011})
            return httpx.Response(404)

        with TestSession() as db:
            before_task_count = len(db.execute(select(ExecutionTask)).scalars().all())
            with httpx.Client(transport=httpx.MockTransport(mock_handler)) as mock_http:
                debug_res = execute_case_debug_sync(
                    db=db,
                    project_id=pid,
                    env_id=env_id,
                    endpoint_id=order_ep["id"],
                    case_id=None,
                    name="订单草稿调试",
                    body_type="json",
                    request_headers={"Authorization": "Bearer {{token}}"},
                    request_params={},
                    request_body={},
                    extractors=[],
                    assertions=[
                        {"type": "status_code", "operator": "eq", "expected": 200},
                        {"type": "jsonpath", "expression": "$.data.owner_id", "operator": "eq", "expected": "{{uid}}"},
                    ],
                    include_dependencies=True,
                    http_client=mock_http,
                )
            after_task_count = len(db.execute(select(ExecutionTask)).scalars().all())
            assert debug_res["status"] == "passed"
            assert debug_res["dependency_count"] == 1
            assert len(debug_res["steps"]) == 2
            assert before_task_count == after_task_count

        # 7. 报告列表/详情带 env_name，支持一键重跑（仅重跑失败 / 全量）及删除报告（运行中拦截 409）
        with TestSession() as db:
            t_done = ExecutionTask(
                project_id=pid,
                env_id=env_id,
                status="completed",
                trigger_source="manual",
                total_count=2,
                passed_count=1,
                failed_count=1,
                duration_ms=200,
            )
            t_running = ExecutionTask(
                project_id=pid,
                env_id=env_id,
                status="running",
                trigger_source="manual",
                total_count=1,
            )
            db.add_all([t_done, t_running])
            db.flush()
            db.add_all(
                [
                    ExecutionLog(
                        task_id=t_done.id,
                        case_id=cases[0]["id"],
                        case_name=cases[0]["name"],
                        status="passed",
                        request_snapshot={},
                        response_status=200,
                        response_time_ms=50,
                    ),
                    ExecutionLog(
                        task_id=t_done.id,
                        case_id=cases[1]["id"],
                        case_name=cases[1]["name"],
                        status="failed",
                        request_snapshot={},
                        response_status=500,
                        response_time_ms=80,
                    ),
                ]
            )
            db.commit()
            done_tid, running_tid = t_done.id, t_running.id

        # 避免 TestClient 后台线程真正发外网请求，mock run_execution_task 为空函数验证排队结果
        monkeypatch.setattr("app.api.tasks.run_execution_task", lambda *_a, **_kw: None)

        task_list = client.get(f"/api/projects/{pid}/tasks", headers=admin_headers).json()
        assert any(t["id"] == done_tid and t["env_name"] == "local-mock" for t in task_list)

        rerun_failed = client.post(
            f"/api/tasks/{done_tid}/rerun",
            headers=admin_headers,
            json={"failed_only": True},
        )
        assert rerun_failed.status_code == 202
        assert rerun_failed.json()["total_count"] == 1
        assert rerun_failed.json()["trigger_source"] == "rerun"

        rerun_all = client.post(
            f"/api/tasks/{done_tid}/rerun",
            headers=admin_headers,
            json={"failed_only": False},
        )
        assert rerun_all.status_code == 202
        assert rerun_all.json()["total_count"] == 2

        assert client.delete(f"/api/tasks/{running_tid}", headers=admin_headers).status_code == 409
        assert client.delete(f"/api/tasks/{done_tid}", headers=admin_headers).status_code == 204
    finally:
        app.dependency_overrides.pop(get_db, None)
        mem_engine.dispose()


def test_alembic_0002_v3_columns_and_legacy_ensure_schema_updates(tmp_path: Path) -> None:
    """验证 Alembic 0002 迁移新列完整，以及旧库升级时 ensure_schema_updates 幂等补齐所有 V3 新列。"""
    db_file = tmp_path / "v3_migration.db"
    db_url = f"sqlite:///{db_file}"
    backend_dir = Path(__file__).resolve().parents[1]

    cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    # 先升到 v2 (0001)，模拟旧版线上 SQLite 库，再用 ensure_schema_updates 验证幂等补列
    alembic_command.upgrade(cfg, "0001_initial_v2")
    eng_v2 = create_engine(db_url)
    ensure_schema_updates(eng_v2)
    insp_v2 = inspect(eng_v2)
    assert {"default_headers", "timeout_seconds", "verify_ssl"}.issubset(
        {c["name"] for c in insp_v2.get_columns("environments")}
    )
    assert "tags" in {c["name"] for c in insp_v2.get_columns("api_endpoints")}
    assert {"enabled", "body_type"}.issubset(
        {c["name"] for c in insp_v2.get_columns("test_cases")}
    )
    eng_v2.dispose()

    # 再在干净库上走标准 Alembic upgrade head -> downgrade 0001 -> upgrade head
    db_file2 = tmp_path / "v3_clean.db"
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file2}")
    alembic_command.upgrade(cfg, "head")
    eng_head = create_engine(f"sqlite:///{db_file2}")
    insp = inspect(eng_head)
    assert "body_type" in {c["name"] for c in insp.get_columns("test_cases")}
    assert "tags" in {c["name"] for c in insp.get_columns("api_endpoints")}
    assert "verify_ssl" in {c["name"] for c in insp.get_columns("environments")}
    eng_head.dispose()

    alembic_command.downgrade(cfg, "0001_initial_v2")
    alembic_command.upgrade(cfg, "head")


def test_swagger_and_postman_parsers_populate_tags() -> None:
    """验证 OpenAPI tags 与 Postman 目录路径均正确写入 ParsedEndpoint.tags。"""
    openapi_spec = {
        "openapi": "3.0.0",
        "paths": {
            "/v1/users": {"get": {"tags": ["Users", "Admin"], "summary": "用户列表"}},
        },
    }
    eps, _ = parse_api_document(openapi_spec)
    assert eps[0].tags == ["Users", "Admin"]

    pm_spec = {
        "item": [
            {
                "name": "Orders",
                "item": [
                    {
                        "name": "Create",
                        "request": {"method": "POST", "url": {"path": ["v1", "orders"]}},
                    }
                ],
            }
        ]
    }
    pm_eps, _ = parse_api_document(pm_spec)
    assert pm_eps[0].tags == ["Orders"]


def test_engine_directory_remains_framework_free() -> None:
    """架构红线守卫：backend/app/engine/ 严禁导入 FastAPI 或 SQLAlchemy。"""
    engine_dir = Path(__file__).resolve().parents[1] / "app" / "engine"
    for py_file in sorted(engine_dir.glob("*.py")):
        content = py_file.read_text(encoding="utf-8")
        assert "fastapi" not in content.lower(), f"{py_file.name} must not import fastapi"
        assert "sqlalchemy" not in content.lower(), f"{py_file.name} must not import sqlalchemy"


def test_batch_delete_endpoints_cascades_cases_and_blocks_viewer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证接口批量删除会同步级联清理关联用例与套件绑定，且拦截 viewer 越权操作。"""
    mem_engine, TestSession = _create_isolated_db()
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "auth_guest_demo_enabled", True)
    monkeypatch.setattr(settings, "jwt_secret_key", "v3_batch_delete_endpoint_secret")

    def _override_get_db():
        s = TestSession()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        client = TestClient(app)
        admin_token = client.post(
            "/api/auth/register", json={"username": "ep_admin", "password": "Password123"}
        ).json()["access_token"]
        admin_headers = {"Authorization": f"Bearer {admin_token}"}
        guest_token = client.post("/api/auth/guest").json()["access_token"]
        guest_headers = {"Authorization": f"Bearer {guest_token}"}

        demo = client.post("/api/projects/init-demo", headers=admin_headers).json()
        pid = demo["project"]["id"]
        suite_id = demo["suite_id"]

        eps = client.get(f"/api/projects/{pid}/endpoints", headers=admin_headers).json()
        assert len(eps) == 3
        del_ids = [eps[0]["id"], eps[1]["id"], eps[1]["id"]]  # 故意含重复 ID 验证去重
        keep_id = eps[2]["id"]

        # viewer 角色不允许批量删除接口（403）
        assert (
            client.post(
                "/api/endpoints/batch-delete",
                headers=guest_headers,
                json={"endpoint_ids": del_ids},
            ).status_code
            == 403
        )

        # admin 批量删除前 2 个接口（关联登录 1 条 + 订单 2 条 = 3 条用例）
        res = client.post(
            "/api/endpoints/batch-delete",
            headers=admin_headers,
            json={"endpoint_ids": del_ids},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["deleted_count"] == 2
        assert body["deleted_cases_count"] == 3

        remaining_eps = client.get(f"/api/projects/{pid}/endpoints", headers=admin_headers).json()
        assert [e["id"] for e in remaining_eps] == [keep_id]

        # SQLite 下确认关联用例与套件绑定也已干净清理，无孤儿用例
        remaining_cases = client.get(f"/api/projects/{pid}/cases", headers=admin_headers).json()
        assert len(remaining_cases) == 1
        assert remaining_cases[0]["endpoint_id"] == keep_id

        suite_detail = client.get(f"/api/suites/{suite_id}", headers=admin_headers).json()
        assert suite_detail["case_count"] == 1
    finally:
        app.dependency_overrides.pop(get_db, None)
        mem_engine.dispose()
