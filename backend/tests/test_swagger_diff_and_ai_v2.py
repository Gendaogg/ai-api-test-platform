import json
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.main import app
from app.models import test_case as test_case_model
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.execution import ExecutionLog, ExecutionTask
from app.models.project import Project
from app.services.ai_service import (
    cluster_failed_logs,
    generate_case_heal_patch,
    summarize_task_failures,
)
from app.services.swagger_diff import compute_endpoint_diff
from app.services.swagger_parser import ParsedEndpoint


class _FakeLLM:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.recorded_messages: list[list[dict[str, str]]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        self.recorded_messages.append([dict(m) for m in kwargs["messages"]])
        content = self._responses.pop(0)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )


def test_compute_endpoint_diff_detects_breaking_changes_and_impacted_cases() -> None:
    """契约 Diff 准确识别新增、破坏性修改、废弃接口及其受影响的存量用例。"""
    existing = [
        {
            "id": 1,
            "name": "登录",
            "method": "POST",
            "path": "/api/login",
            "headers_schema": {},
            "params_schema": {},
            "body_schema": {"email": "a@b.com", "password": "123"},
            "description": "鉴权: 免鉴权",
        },
        {
            "id": 2,
            "name": "旧版查询",
            "method": "GET",
            "path": "/api/legacy",
            "headers_schema": {},
            "params_schema": {},
            "body_schema": {},
            "description": None,
        },
        {
            "id": 3,
            "name": "健康检查",
            "method": "GET",
            "path": "/health",
            "headers_schema": {},
            "params_schema": {},
            "body_schema": {},
            "description": None,
        },
    ]
    incoming = [
        ParsedEndpoint(
            name="登录",
            method="POST",
            path="/api/login",
            body_schema={"username": "a", "password": 123456},  # email 被删 + password 类型变更
            description="鉴权: 免鉴权",
        ),
        ParsedEndpoint(name="健康检查", method="GET", path="/health"),
        ParsedEndpoint(name="新建订单", method="POST", path="/api/orders", body_schema={"amount": 100}),
    ]
    cases_map = {
        1: [{"case_id": 101, "case_name": "正常登录", "category": "functional"}],
        2: [{"case_id": 102, "case_name": "旧接口查询", "category": "functional"}],
    }

    diff = compute_endpoint_diff(existing, incoming, cases_map)

    assert diff["summary"]["added_count"] == 1
    assert diff["summary"]["modified_count"] == 1
    assert diff["summary"]["removed_count"] == 1
    assert diff["summary"]["unchanged_count"] == 1
    assert diff["summary"]["breaking_count"] == 2
    assert diff["summary"]["impacted_case_count"] == 2

    mod = diff["modified"][0]
    assert mod["breaking"] is True
    assert mod["impacted_cases"][0]["case_id"] == 101
    change_types = {(c["field"], c["change_type"]) for c in mod["changes"]}
    assert ("email", "removed") in change_types
    assert ("username", "added") in change_types
    assert ("password", "type_changed") in change_types


def test_cluster_failed_logs_detects_auth_cascade_and_summarizes_with_llm() -> None:
    """失败日志确定性聚类：识别登录失败引发的下游 401 级联失败，并喂给 AI 汇总。"""
    logs = [
        {
            "id": 1,
            "case_id": 10,
            "case_name": "用户登录",
            "status": "failed",
            "request_snapshot": {"method": "POST", "url": "http://mock/api/login"},
            "response_status": 401,
            "response_body": '{"detail": "bad creds"}',
            "assertion_results": [],
            "error_message": None,
        },
        {
            "id": 2,
            "case_id": 11,
            "case_name": "查订单",
            "status": "failed",
            "request_snapshot": {"method": "GET", "url": "http://mock/api/orders/1"},
            "response_status": 401,
            "response_body": '{"detail": "unauthorized"}',
            "assertion_results": [],
            "error_message": None,
        },
        {
            "id": 3,
            "case_id": 12,
            "case_name": "故障接口",
            "status": "failed",
            "request_snapshot": {"method": "GET", "url": "http://mock/api/buggy"},
            "response_status": 500,
            "response_body": '{"detail": "NPE"}',
            "assertion_results": [],
            "error_message": None,
        },
    ]

    clusters, cascade = cluster_failed_logs(logs)
    assert cascade is True
    assert len(clusters) == 2
    assert clusters[0]["fingerprint"] == "http_auth:401"
    assert clusters[0]["count"] == 2
    assert clusters[1]["fingerprint"] == "http_5xx:500:/api/buggy"

    fake_llm = _FakeLLM(["### ① 失败聚类与根因总览\n登录失败引发下游 401 级联。"])
    summary, returned_clusters, returned_cascade, model_name = summarize_task_failures(
        task_info={"id": 9, "total_count": 3, "passed_count": 0, "failed_count": 3, "duration_ms": 200},
        logs=logs,
        client=fake_llm,
        model="fake-model",
    )
    assert model_name == "fake-model"
    assert returned_cascade is True
    assert len(returned_clusters) == 2
    assert "级联" in summary


def test_generate_case_heal_patch_blocks_5xx_cheating_and_retries() -> None:
    """防骗绿红线：若 AI 试图把状态码断言改成 500 掩盖 Bug，Pydantic 强制拒绝并回传重试。"""
    cheating_patch = {
        "can_auto_heal": True,
        "reason": "把断言改成 500 让测试通过",
        "patched_assertions": [{"type": "status_code", "operator": "eq", "expected": 500}],
    }
    honest_reject = {
        "can_auto_heal": False,
        "reason": "后端返回 HTTP 500 属于服务端真实异常，不应通过修改断言掩盖缺陷。",
    }
    fake_llm = _FakeLLM([json.dumps(cheating_patch), json.dumps(honest_reject)])

    patch, attempts, _ = generate_case_heal_patch(
        log_context={
            "case_name": "故障接口",
            "status": "failed",
            "request_snapshot": {
                "method": "GET",
                "url": "http://mock/buggy",
                "headers": {"Authorization": "Bearer REAL_SECRET_TOKEN_999999999"},
            },
            "response_status": 500,
            "response_body": '{"detail": "NullPointerException"}',
            "assertion_results": [],
        },
        current_case={"name": "故障接口", "assertions": [{"type": "status_code", "operator": "eq", "expected": 200}]},
        client=fake_llm,
        model="fake-model",
    )

    assert attempts == 2
    assert patch.can_auto_heal is False
    # 确认发给大模型的上下文已脱敏
    assert "REAL_SECRET_TOKEN_999999999" not in fake_llm.recorded_messages[0][1]["content"]
    # 确认第 2 次重试时将防 5xx 校验错因回传给了大模型
    assert "5xx" in fake_llm.recorded_messages[1][-1]["content"]


def test_diff_swagger_and_apply_heal_endpoints_end_to_end() -> None:
    """端到端验证 diff-swagger 不污染数据库，以及 apply-heal 人工确认应用补丁。"""
    mem_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=mem_engine)
    TestSession = sessionmaker(bind=mem_engine, autoflush=False, autocommit=False)

    with TestSession() as db:
        project = Project(name="Diff与自愈测试")
        db.add(project)
        db.flush()
        env = Environment(project_id=project.id, name="dev", base_url="http://127.0.0.1:8000", variables={})
        ep = ApiEndpoint(
            project_id=project.id,
            name="创建用户",
            method="POST",
            path="/api/users",
            body_schema={"email": "a@b.com"},
        )
        db.add_all([env, ep])
        db.flush()
        tc = test_case_model.TestCase(
            project_id=project.id,
            endpoint_id=ep.id,
            name="正向创建用户",
            assertions=[{"type": "status_code", "operator": "eq", "expected": 200}],
        )
        db.add(tc)
        db.flush()
        task = ExecutionTask(project_id=project.id, env_id=env.id, status="completed", total_count=1, failed_count=1)
        db.add(task)
        db.flush()
        log = ExecutionLog(
            task_id=task.id,
            case_id=tc.id,
            case_name=tc.name,
            status="failed",
            request_snapshot={"method": "POST", "url": "http://127.0.0.1:8000/api/users"},
            response_status=201,
            response_body='{"id": "u-1"}',
            assertion_results=[{"rule": {"type": "status_code", "operator": "eq", "expected": 200}, "actual": 201, "passed": False}],
        )
        db.add(log)
        db.commit()
        pid, case_id, log_id = project.id, tc.id, log.id

    def _override_get_db():
        s = TestSession()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        client = TestClient(app)

        # 1. diff-swagger 预览（不改库）
        new_spec = {
            "openapi": "3.0.3",
            "info": {"title": "v2", "version": "2.0"},
            "paths": {
                "/api/users": {
                    "post": {
                        "summary": "创建用户",
                        "requestBody": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {"email": {"type": "string"}, "nickname": {"type": "string"}},
                                    }
                                }
                            }
                        },
                        "responses": {"201": {"description": "Created"}},
                    }
                },
                "/api/orders": {"get": {"summary": "订单列表", "responses": {"200": {"description": "OK"}}}},
            },
        }
        diff_resp = client.post(
            f"/api/projects/{pid}/endpoints/diff-swagger",
            json={"spec": new_spec},
        )
        assert diff_resp.status_code == 200
        diff_json = diff_resp.json()
        assert diff_json["summary"]["added_count"] == 1
        assert diff_json["summary"]["modified_count"] == 1
        assert diff_json["summary"]["impacted_case_count"] == 1
        # 确认数据库里的接口数量仍是 1（未写库）
        assert len(client.get(f"/api/projects/{pid}/endpoints").json()) == 1

        # 2. 拒绝应用 can_auto_heal=False 的补丁
        bad_apply = client.post(
            f"/api/logs/{log_id}/apply-heal",
            json={"patch": {"can_auto_heal": False, "reason": "服务端异常"}},
        )
        assert bad_apply.status_code == 400

        # 3. 人工确认应用合法补丁（200 -> 201）
        ok_apply = client.post(
            f"/api/logs/{log_id}/apply-heal",
            json={
                "patch": {
                    "can_auto_heal": True,
                    "reason": "创建接口契约返回 HTTP 201",
                    "patched_assertions": [
                        {"type": "status_code", "operator": "eq", "expected": 201},
                        {"type": "jsonpath", "expression": "$.id", "operator": "exists", "expected": True},
                    ],
                }
            },
        )
        assert ok_apply.status_code == 200
        assert ok_apply.json()["updated_fields"] == ["assertions"]

        # 确认数据库中的用例断言已更新
        updated_case = client.get(f"/api/cases/{case_id}").json()
        assert updated_case["assertions"][0]["expected"] == 201
    finally:
        app.dependency_overrides.pop(get_db, None)
        mem_engine.dispose()
