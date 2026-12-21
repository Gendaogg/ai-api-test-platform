import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import endpoints as endpoints_api
from app.core.database import Base, ensure_schema_updates, get_db
from app.engine.context import RuntimeContext
from app.engine.executor import CaseExecutor, CaseSpec
from app.engine.lineage import CaseLineageInput, analyze_case_lineage
from app.engine.sanitizer import mask_secret_value, sanitize_data, sanitize_request_snapshot
from app.main import app
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.project import Project
from app.services import ai_service


class _FakeCompletions:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.recorded_messages: list[list[dict[str, str]]] = []

    def create(self, **kwargs: Any) -> Any:
        self.recorded_messages.append([dict(m) for m in kwargs["messages"]])
        content = self._responses.pop(0)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )


class _FakeOpenAIClient:
    def __init__(self, responses: list[str]) -> None:
        self.completions = _FakeCompletions(responses)
        self.chat = SimpleNamespace(completions=self.completions)


def _create_isolated_db():
    mem_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=mem_engine)
    SessionCls = sessionmaker(bind=mem_engine, autoflush=False, autocommit=False)
    return mem_engine, SessionCls


def test_sanitizer_preserves_unrendered_placeholders_while_masking_real_secrets() -> None:
    """未渲染的 {{token}} / {{session_id}} 必须保留原样暴露断链，而真实密钥仍严格脱敏。"""
    assert mask_secret_value("Bearer {{token}}") == "Bearer {{token}}"
    assert mask_secret_value("{{refresh_token}}") == "{{refresh_token}}"

    real_bearer = mask_secret_value("Bearer eyJhbGciOiJIUzI1NiJ9.realpayload.sig1234")
    assert real_bearer.startswith("Bearer ")
    assert "realpayload" not in real_bearer
    assert "****" in real_bearer

    sanitized_body = sanitize_data(
        {
            "refresh_token": "{{refresh_token}}",
            "password": "SuperSecretPassword123!",
            "access_token": "eyJhbGciOiJIUzI1NiJ9.payload.abcd",
        }
    )
    assert sanitized_body["refresh_token"] == "{{refresh_token}}"
    assert sanitized_body["password"] == "***"
    assert "payload" not in sanitized_body["access_token"]

    snap = sanitize_request_snapshot(
        {
            "method": "GET",
            "url": "http://mock.local/api/v1/posts/99999999",
            "path_params": {"id": 99999999, "token": "{{token}}"},
            "headers": {
                "Authorization": "Bearer {{token}}",
                "Cookie": "SESSION_ID={{session_id}}; auth_secret=real_cookie_secret_9876",
            },
            "params": {},
            "body": {},
        }
    )
    assert snap["headers"]["Authorization"] == "Bearer {{token}}"
    assert "SESSION_ID={{session_id}}" in snap["headers"]["Cookie"]
    assert "real_cookie_secret_9876" not in snap["headers"]["Cookie"]
    assert snap["path_params"] == {"id": 99999999, "token": "{{token}}"}


def test_executor_path_params_override_without_polluting_context_and_req_echo_vars() -> None:
    """验证用例级 path_params 局部覆写不污染共享上下文，以及 {{_req_<field>}} 动态值回显断言。"""
    seen_requests: list[tuple[str, str, Any]] = []
    registered_emails: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        seen_requests.append((request.method, request.url.path, body))
        if request.url.path == "/api/v1/auth/register":
            email = body["email"]
            if email in registered_emails:
                return httpx.Response(status_code=409, json={"code": 409, "message": "duplicate"})
            registered_emails.add(email)
            return httpx.Response(
                status_code=201,
                json={"code": 0, "data": {"id": 42, "email": email, "username": body["username"]}},
            )
        if request.url.path == "/api/v1/posts/99999999":
            return httpx.Response(status_code=404, json={"code": 404, "message": "not found"})
        if request.url.path == "/api/v1/posts/42":
            return httpx.Response(status_code=200, json={"code": 0, "data": {"id": 42}})
        return httpx.Response(status_code=400, json={"code": 400})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        ctx = RuntimeContext({})
        executor = CaseExecutor(base_url="http://mock.local", context=ctx, client=client)

        register_spec = CaseSpec(
            case_id=1,
            case_name="动态唯一注册并校验回显",
            method="POST",
            path="/api/v1/auth/register",
            body={"email": "{{$random_email}}", "username": "paw_{{$uuid_short(8)}}"},
            extractors=[{"var_name": "id", "source": "body", "expression": "$.data.id"}],
            assertions=[
                {"type": "status_code", "operator": "eq", "expected": 201},
                {"type": "jsonpath", "expression": "$.data.email", "operator": "eq", "expected": "{{_req_email}}"},
                {"type": "jsonpath", "expression": "$.data.username", "operator": "eq", "expected": "{{_req_username}}"},
            ],
        )
        # 连续跑 2 次注册用例都不冲突，且都能精确断言本次动态生成的 email 回显
        res_reg_1 = executor.run_case(register_spec, client=client)
        res_reg_2 = executor.run_case(register_spec, client=client)
        assert res_reg_1.status == "passed"
        assert res_reg_2.status == "passed"
        assert len(registered_emails) == 2
        assert ctx.get("id") == 42
        # 瞬态回显变量绝不能污染全局上下文
        assert ctx.get("_req_email") is None

        # 安全用例局部覆写 path_params={"id": 99999999}，不得污染 ctx["id"] == 42
        res_404 = executor.run_case(
            CaseSpec(
                case_id=2,
                case_name="查询不存在帖子（越权/404）",
                method="GET",
                path="/api/v1/posts/{{id}}",
                path_params={"id": 99999999},
                assertions=[{"type": "status_code", "operator": "eq", "expected": 404}],
            ),
            client=client,
        )
        assert res_404.status == "passed"
        assert res_404.request_snapshot["url"].endswith("/api/v1/posts/99999999")
        assert res_404.request_snapshot["path_params"] == {"id": 99999999}
        assert ctx.get("id") == 42

        # 紧随其后的正向用例不配 path_params，继续消费上游真实 id=42
        res_ok = executor.run_case(
            CaseSpec(
                case_id=3,
                case_name="查询刚创建的帖子",
                method="GET",
                path="/api/v1/posts/{{id}}",
                assertions=[{"type": "status_code", "operator": "eq", "expected": 200}],
            ),
            client=client,
        )
        assert res_ok.status == "passed"
        assert res_ok.request_snapshot["url"].endswith("/api/v1/posts/42")


def test_lineage_ignores_local_path_params_and_req_echo_vars() -> None:
    """血缘分析应忽略本用例 path_params 局部覆写的路径变量以及瞬态 _req_* 回显变量。"""
    clean_report = analyze_case_lineage(
        cases=[
            CaseLineageInput(
                case_id=1,
                case_name="动态注册",
                order_index=10,
                path="/api/v1/auth/register",
                body={"email": "{{$random_email}}"},
                assertions=[
                    {"type": "jsonpath", "expression": "$.data.email", "operator": "eq", "expected": "{{_req_email}}"}
                ],
            ),
            CaseLineageInput(
                case_id=2,
                case_name="查询不存在帖子",
                order_index=20,
                path="/api/v1/posts/{{id}}",
                path_params={"id": 99999999},
                assertions=[{"type": "status_code", "operator": "eq", "expected": 404}],
            ),
        ],
        env_var_names=set(),
    )
    assert clean_report["issue_count"] == 0
    assert clean_report["nodes"][0]["consumed_vars"] == []
    assert clean_report["nodes"][1]["consumed_vars"] == []

    broken_report = analyze_case_lineage(
        cases=[
            CaseLineageInput(
                case_id=3,
                case_name="未覆写路径参数且无上游",
                order_index=10,
                path="/api/v1/posts/{{id}}",
                path_params={},
            )
        ],
        env_var_names=set(),
    )
    assert broken_report["issue_count"] == 1
    assert broken_report["issues"][0]["var_name"] == "id"
    assert broken_report["issues"][0]["issue_type"] == "missing_producer"


def test_probe_auto_uniqueifies_non_login_post_and_binds_login_context() -> None:
    """验证非登录 POST 自动去重唯一字段、登录接口自动绑定环境变量、未就绪路径参数安全跳过探针。"""
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        captured.append({"path": request.url.path, "body": body})
        return httpx.Response(status_code=200, json={"code": 0, "data": {"ok": True}})

    env_vars = {"email": "demo@pawplanet.cn", "password": "RealPassword123!"}
    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_http:
        # 1. 非登录 POST：email/phone/username 自动随机唯一化，绝不撞已有登录邮箱，password 绑定真实环境密码
        s1, raw1 = ai_service.probe_endpoint_raw_and_sample(
            base_url="http://mock.local",
            endpoint_info={
                "method": "POST",
                "path": "/api/v1/auth/register",
                "body_schema": {
                    "email": "user@example.com",
                    "phone": "13800138000",
                    "username": "alice",
                    "password": "string",
                },
            },
            env_vars=env_vars,
            client=mock_http,
            auto_unique_fields=True,
            auto_bind_context_fields=True,
        )
        assert s1["ok"] is True and raw1 is not None
        reg_body = captured[0]["body"]
        assert reg_body["email"] != "user@example.com" and reg_body["email"] != "demo@pawplanet.cn"
        assert "@" in reg_body["email"]
        assert reg_body["phone"] != "13800138000" and len(reg_body["phone"]) == 11
        assert reg_body["username"].startswith("alice_")
        assert reg_body["password"] == "RealPassword123!"

        # 2. 登录 POST：自动绑定真实环境变量 email/password
        s2, _ = ai_service.probe_endpoint_raw_and_sample(
            base_url="http://mock.local",
            endpoint_info={
                "method": "POST",
                "path": "/api/v1/auth/login",
                "body_schema": {"email": "user@example.com", "password": "string"},
            },
            env_vars=env_vars,
            client=mock_http,
            auto_unique_fields=False,
            auto_bind_context_fields=True,
        )
        assert s2["ok"] is True
        assert captured[1]["body"] == env_vars

        # 3. 路径占位符尚无可用值：直接跳过网络请求不发无效 404/422
        s3, raw3 = ai_service.probe_endpoint_raw_and_sample(
            base_url="http://mock.local",
            endpoint_info={"method": "GET", "path": "/api/v1/posts/{{post_id}}"},
            env_vars=env_vars,
            client=mock_http,
        )
        assert s3["ok"] is False
        assert s3.get("skipped") is True
        assert raw3 is None
        assert len(captured) == 2


def test_generate_test_cases_probe_self_repair_retry_and_final_warning() -> None:
    """验证真实 2xx 探针反查拦截错误 JSONPath/幻觉 Header 并回传错因自愈重试。"""
    raw_probe = {
        "status_code": 200,
        "response_time_ms": 45,
        "headers": {"content-type": "application/json"},
        "set_cookie_headers": [],
        "cookies": {},
        "body": {
            "code": 0,
            "message": "ok",
            "data": {
                "tokens": {
                    "access_token": "eyJ-real-access",
                    "refresh_token": "eyJ-real-refresh",
                }
            },
        },
    }

    bad_payload = {
        "cases": [
            {
                "name": "正常登录",
                "category": "functional",
                "order_index": 10,
                "request_headers": {},
                "path_params": {},
                "request_params": {},
                "request_body": {"email": "{{email}}", "password": "{{password}}"},
                "extractors": [
                    {"var_name": "token", "source": "body", "expression": "$.data.tokens.access_token"},
                    {"var_name": "refresh_token", "source": "body", "expression": "$.data.refresh_token"},
                ],
                "assertions": [
                    {"type": "status_code", "operator": "eq", "expected": 200},
                    {"type": "header", "expression": "X-Content-Type-Options", "operator": "exists", "expected": True},
                ],
            },
            {
                "name": "空密码边界",
                "category": "boundary",
                "order_index": 20,
                "request_body": {"email": "{{email}}", "password": ""},
                "assertions": [{"type": "status_code", "operator": "in", "expected": [400, 422]}],
            },
            {
                "name": "错误密码安全",
                "category": "security",
                "order_index": 30,
                "request_body": {"email": "{{email}}", "password": "wrong"},
                "assertions": [{"type": "status_code", "operator": "eq", "expected": 401}],
            },
        ]
    }

    fixed_payload = json.loads(json.dumps(bad_payload))
    fixed_payload["cases"][0]["extractors"][1]["expression"] = "$.data.tokens.refresh_token"
    fixed_payload["cases"][0]["assertions"] = [
        {"type": "status_code", "operator": "eq", "expected": 200},
        {"type": "jsonpath", "expression": "$.data.tokens.refresh_token", "operator": "exists", "expected": True},
    ]

    # 场景 1：第 1 次探针反查拦截，第 2 次自愈成功
    fake_llm = _FakeOpenAIClient(
        [
            json.dumps(bad_payload, ensure_ascii=False),
            json.dumps(fixed_payload, ensure_ascii=False),
        ]
    )
    warnings_ok: list[str] = []
    result, attempts, _ = ai_service.generate_test_cases(
        endpoint_info={"name": "用户登录", "method": "POST", "path": "/api/v1/auth/login"},
        project_required_vars=["token", "refresh_token"],
        raw_probe_response=raw_probe,
        extractor_warnings_out=warnings_ok,
        max_retries=2,
        client=fake_llm,
        model="fake-model",
    )
    assert attempts == 2
    assert warnings_ok == []
    assert result.cases[0].extractors[1].expression == "$.data.tokens.refresh_token"
    retry_prompt = fake_llm.completions.recorded_messages[1][-1]["content"]
    assert "$.data.refresh_token" in retry_prompt
    assert "X-Content-Type-Options" in retry_prompt

    # 场景 2：重试耗尽仍不匹配时降级返回用例并带出 extractor_warnings 提醒人工核对
    fake_llm_exhaust = _FakeOpenAIClient([json.dumps(bad_payload, ensure_ascii=False)] * 2)
    warnings_left: list[str] = []
    result2, attempts2, _ = ai_service.generate_test_cases(
        endpoint_info={"name": "用户登录", "method": "POST", "path": "/api/v1/auth/login"},
        raw_probe_response=raw_probe,
        extractor_warnings_out=warnings_left,
        max_retries=1,
        client=fake_llm_exhaust,
        model="fake-model",
    )
    assert attempts2 == 2
    assert len(result2.cases) == 3
    assert len(warnings_left) >= 2


def test_chained_whitebox_batch_ai_relay_and_preview_lineage_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """端到端验证：服务端白盒接力会话（密钥不外泄）、破坏性试跑跳过、入库前血缘预检及 path_params 持久化/克隆。"""
    ai_service.clear_batch_relay_session()
    _, SessionCls = _create_isolated_db()

    def override_get_db():
        db = SessionCls()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    probe_calls: list[dict[str, Any]] = []
    llm_recorded_kwargs: list[dict[str, Any]] = []

    def fake_probe_raw_and_sample(**kwargs: Any):
        probe_calls.append(dict(kwargs))
        ep_path = kwargs["endpoint_info"]["path"]
        env_vars = kwargs.get("env_vars") or {}
        if ep_path == "/api/v1/auth/login":
            raw = {
                "status_code": 200,
                "response_time_ms": 20,
                "headers": {"content-type": "application/json"},
                "set_cookie_headers": [],
                "cookies": {},
                "body": {
                    "code": 0,
                    "data": {
                        "tokens": {
                            "access_token": "eyJ-SUPER-SECRET-ACCESS-999",
                            "refresh_token": "eyJ-SUPER-SECRET-REFRESH-888",
                        }
                    },
                },
            }
            sample = {
                "ok": True,
                "request_url": "http://mock.local/api/v1/auth/login",
                "status_code": 200,
                "response_time_ms": 20,
                "content_type": "application/json",
                "body_is_json": True,
                "response_body_sample": {
                    "code": 0,
                    "data": {"tokens": {"access_token": "eyJ-****-999", "refresh_token": "eyJ-****-888"}},
                },
                "set_cookie_names": [],
            }
            return sample, raw
        if ep_path == "/api/v1/auth/refresh":
            # 确认下游试跑拿到了上游登录提取并写入服务端接力会话的真实 token / refresh_token
            assert env_vars.get("token") == "eyJ-SUPER-SECRET-ACCESS-999"
            assert env_vars.get("refresh_token") == "eyJ-SUPER-SECRET-REFRESH-888"
            raw = {
                "status_code": 200,
                "response_time_ms": 15,
                "headers": {"content-type": "application/json"},
                "set_cookie_headers": [],
                "cookies": {},
                "body": {"code": 0, "data": {"tokens": {"access_token": "eyJ-NEW-ACCESS-777"}}},
            }
            sample = {
                "ok": True,
                "request_url": "http://mock.local/api/v1/auth/refresh",
                "status_code": 200,
                "response_time_ms": 15,
                "content_type": "application/json",
                "body_is_json": True,
                "response_body_sample": {"code": 0, "data": {"tokens": {"access_token": "eyJ-****-777"}}},
                "set_cookie_names": [],
            }
            return sample, raw
        raise AssertionError(f"Unexpected probe for {ep_path}")

    def fake_generate_cases(**kwargs: Any):
        llm_recorded_kwargs.append(dict(kwargs))
        ep_path = kwargs["endpoint_info"]["path"]
        if ep_path == "/api/v1/auth/login":
            payload = {
                "cases": [
                    {
                        "name": "正常登录提取双 Token",
                        "category": "functional",
                        "order_index": 10,
                        "request_body": {"email": "{{email}}", "password": "{{password}}"},
                        "extractors": [
                            {"var_name": "token", "source": "body", "expression": "$.data.tokens.access_token"},
                            {"var_name": "refresh_token", "source": "body", "expression": "$.data.tokens.refresh_token"},
                        ],
                        "assertions": [{"type": "status_code", "operator": "eq", "expected": 200}],
                    },
                    {
                        "name": "缺密码边界",
                        "category": "boundary",
                        "order_index": 20,
                        "request_body": {"email": "{{email}}"},
                        "assertions": [{"type": "status_code", "operator": "in", "expected": [400, 422]}],
                    },
                    {
                        "name": "错误凭证安全",
                        "category": "security",
                        "order_index": 30,
                        "request_body": {"email": "{{email}}", "password": "wrong"},
                        "assertions": [{"type": "status_code", "operator": "eq", "expected": 401}],
                    },
                ]
            }
        elif ep_path == "/api/v1/auth/refresh":
            payload = {
                "cases": [
                    {
                        "name": "正常刷新 Token",
                        "category": "functional",
                        "order_index": 10,
                        "request_headers": {"Authorization": "Bearer {{token}}"},
                        "request_body": {"refresh_token": "{{refresh_token}}"},
                        "extractors": [
                            {"var_name": "token", "source": "body", "expression": "$.data.tokens.access_token"}
                        ],
                        "assertions": [{"type": "status_code", "operator": "eq", "expected": 200}],
                    },
                    {
                        "name": "空 refresh_token 边界",
                        "category": "boundary",
                        "order_index": 20,
                        "request_body": {"refresh_token": ""},
                        "assertions": [{"type": "status_code", "operator": "in", "expected": [400, 422]}],
                    },
                    {
                        "name": "伪造 refresh_token 安全",
                        "category": "security",
                        "order_index": 30,
                        "request_body": {"refresh_token": "invalid.token"},
                        "assertions": [{"type": "status_code", "operator": "eq", "expected": 401}],
                    },
                ]
            }
        else:
            payload = {
                "cases": [
                    {
                        "name": "删除帖子正向",
                        "category": "functional",
                        "order_index": 10,
                        "request_headers": {"Authorization": "Bearer {{token}}"},
                        "path_params": {},
                        "assertions": [{"type": "status_code", "operator": "eq", "expected": 200}],
                    },
                    {
                        "name": "删除非法 ID 边界",
                        "category": "boundary",
                        "order_index": 20,
                        "request_headers": {"Authorization": "Bearer {{token}}"},
                        "path_params": {"id": "invalid_id"},
                        "assertions": [{"type": "status_code", "operator": "in", "expected": [400, 422]}],
                    },
                    {
                        "name": "删除不存在帖子安全",
                        "category": "security",
                        "order_index": 30,
                        "request_headers": {"Authorization": "Bearer {{token}}"},
                        "path_params": {"id": 99999999},
                        "assertions": [{"type": "status_code", "operator": "eq", "expected": 404}],
                    },
                ]
            }
        from app.schemas.ai import AIGeneratedCaseList

        return AIGeneratedCaseList.model_validate(payload), 1, "mock-model"

    monkeypatch.setattr(endpoints_api, "probe_endpoint_raw_and_sample", fake_probe_raw_and_sample)
    monkeypatch.setattr(endpoints_api, "generate_test_cases", fake_generate_cases)

    try:
        with SessionCls() as db:
            proj = Project(name="PawPlanet", description="统一 envelope 响应")
            db.add(proj)
            db.flush()
            env = Environment(
                project_id=proj.id,
                name="测试环境",
                base_url="http://127.0.0.1:8088",
                variables={"email": "demo@pawplanet.cn", "password": "secret"},
            )
            db.add(env)
            ep_login = ApiEndpoint(
                project_id=proj.id,
                name="用户登录",
                method="POST",
                path="/api/v1/auth/login",
                body_schema={"email": "user@example.com", "password": "string"},
            )
            ep_refresh = ApiEndpoint(
                project_id=proj.id,
                name="刷新令牌",
                method="POST",
                path="/api/v1/auth/refresh",
                headers_schema={"Authorization": "Bearer {{token}}"},
                body_schema={"refresh_token": "string"},
            )
            ep_delete = ApiEndpoint(
                project_id=proj.id,
                name="删除帖子",
                method="DELETE",
                path="/api/v1/posts/{{id}}",
                headers_schema={"Authorization": "Bearer {{token}}"},
            )
            db.add_all([ep_login, ep_refresh, ep_delete])
            db.commit()
            proj_id, env_id = proj.id, env.id
            login_id, refresh_id, delete_id = ep_login.id, ep_refresh.id, ep_delete.id

        with TestClient(app) as client:
            session_id = "batch-relay-test-session"

            # 1. T0 登录生成并写入服务端接力会话
            r1 = client.post(
                f"/api/endpoints/{login_id}/ai-generate-cases",
                json={
                    "count": 3,
                    "probe_env_id": env_id,
                    "auto_probe": True,
                    "batch_session_id": session_id,
                },
            )
            assert r1.status_code == 200, r1.text
            d1 = r1.json()
            assert d1["extracted_relay_var_names"] == ["refresh_token", "token"]
            # 严禁将真实 Token 暴露在 HTTP 响应给前端
            assert "eyJ-SUPER-SECRET-ACCESS-999" not in r1.text
            assert "eyJ-SUPER-SECRET-REFRESH-888" not in r1.text
            # 确认全项目所需变量（id / refresh_token / token）已传入大模型上下文
            assert sorted(llm_recorded_kwargs[0]["project_required_vars"]) == [
                "id",
                "refresh_token",
                "token",
            ]

            # 2. T2 刷新令牌接口复用同一 batch_session_id，自动从服务端内存拿到真实 Token 试跑
            r2 = client.post(
                f"/api/endpoints/{refresh_id}/ai-generate-cases",
                json={
                    "count": 3,
                    "probe_env_id": env_id,
                    "auto_probe": True,
                    "batch_session_id": session_id,
                    "extra_produced_vars": ["token", "refresh_token"],
                },
            )
            assert r2.status_code == 200, r2.text
            assert sorted(llm_recorded_kwargs[1]["existing_produced_vars"]) == [
                "refresh_token",
                "token",
            ]
            assert "eyJ-NEW-ACCESS-777" not in r2.text

            # 3. T3 DELETE 接口开启 skip_destructive_probe=True 时跳过真实试跑（probe_calls 仍为 2 次）
            r3 = client.post(
                f"/api/endpoints/{delete_id}/ai-generate-cases",
                json={
                    "count": 3,
                    "probe_env_id": env_id,
                    "auto_probe": True,
                    "skip_destructive_probe": True,
                    "batch_session_id": session_id,
                    "extra_produced_vars": ["token", "refresh_token"],
                },
            )
            assert r3.status_code == 200, r3.text
            d3 = r3.json()
            assert d3["probe_summary"]["skipped"] is True
            assert len(probe_calls) == 2
            # 确认预览用例携带了 path_params
            assert d3["cases"][2]["path_params"] == {"id": 99999999}

            # 4. 入库前血缘预检接口：正常链（安全用例用 path_params 覆写 id）=> 0 断链
            preview_ok = client.post(
                f"/api/projects/{proj_id}/cases/preview-lineage",
                json={
                    "env_id": env_id,
                    "cases": [
                        {
                            "temp_id": 1,
                            "endpoint_id": login_id,
                            "name": "正常登录",
                            "order_index": 10,
                            "request_body": {"email": "{{email}}", "password": "{{password}}"},
                            "extractors": [
                                {"var_name": "token", "source": "body", "expression": "$.data.tokens.access_token"},
                                {"var_name": "refresh_token", "source": "body", "expression": "$.data.tokens.refresh_token"},
                            ],
                        },
                        {
                            "temp_id": 2,
                            "endpoint_id": refresh_id,
                            "name": "刷新令牌",
                            "order_index": 20,
                            "request_headers": {"Authorization": "Bearer {{token}}"},
                            "request_body": {"refresh_token": "{{refresh_token}}"},
                        },
                        {
                            "temp_id": 3,
                            "endpoint_id": delete_id,
                            "name": "删除不存在帖子",
                            "order_index": 30,
                            "request_headers": {"Authorization": "Bearer {{token}}"},
                            "path_params": {"id": 99999999},
                        },
                    ],
                },
            )
            assert preview_ok.status_code == 200, preview_ok.text
            assert preview_ok.json()["issue_count"] == 0

            # 5. 入库前血缘预检：未覆写 {{id}} 且无上游产出 => 精准报断链
            preview_broken = client.post(
                f"/api/projects/{proj_id}/cases/preview-lineage",
                json={
                    "env_id": env_id,
                    "cases": [
                        {
                            "temp_id": 1,
                            "endpoint_id": delete_id,
                            "name": "删除帖子缺少 id",
                            "order_index": 10,
                            "path_params": {},
                        }
                    ],
                },
            )
            assert preview_broken.status_code == 200
            broken_issues = preview_broken.json()["issues"]
            assert any(i["var_name"] == "id" and i["issue_type"] == "missing_producer" for i in broken_issues)

            # 6. 批量保存含 path_params 的用例并克隆，验证完整持久化
            saved = client.post("/api/cases/batch", json={"cases": [d3["cases"][2]]})
            assert saved.status_code == 201, saved.text
            saved_case = saved.json()[0]
            assert saved_case["path_params"] == {"id": 99999999}

            cloned = client.post(f"/api/cases/{saved_case['id']}/clone")
            assert cloned.status_code == 201, cloned.text
            assert cloned.json()["path_params"] == {"id": 99999999}
    finally:
        app.dependency_overrides.clear()
        ai_service.clear_batch_relay_session()


def test_alembic_0003_case_path_params_and_legacy_backfill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 Alembic 0003_case_path_params 升级/降级以及 ensure_schema_updates 幂等补列。"""
    db_file = tmp_path / "test_v31_migration.db"
    db_url = f"sqlite:///{db_file}"

    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    monkeypatch.setattr("app.core.config.settings.database_url", db_url)

    alembic_command.upgrade(alembic_cfg, "head")
    eng = create_engine(db_url)
    try:
        cols_after_up = {c["name"] for c in inspect(eng).get_columns("test_cases")}
        assert "path_params" in cols_after_up

        # 降级至 0002，确认 path_params 被移除
        alembic_command.downgrade(alembic_cfg, "0002_v3_usability")
        cols_after_down = {c["name"] for c in inspect(eng).get_columns("test_cases")}
        assert "path_params" not in cols_after_down

        # 测试 ensure_schema_updates 在旧 0002 库上能自动幂等补齐 path_params
        ensure_schema_updates(eng)
        cols_after_backfill = {c["name"] for c in inspect(eng).get_columns("test_cases")}
        assert "path_params" in cols_after_backfill
    finally:
        eng.dispose()
