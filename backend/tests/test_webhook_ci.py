import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import Base, get_db
from app.main import app
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.execution import ExecutionLog, ExecutionTask
from app.models.project import Project
from app.models import suite as suite_model
from app.models import test_case as test_case_model


def _create_test_session_factory():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


def _seed_project_data(session_factory) -> dict[str, int]:
    db = session_factory()
    try:
        project = Project(name="Paw Planet API", description="被测宠物社区服务")
        db.add(project)
        db.flush()

        env = Environment(
            project_id=project.id,
            name="prod",
            base_url="https://paw.example.com",
            variables={},
        )
        db.add(env)
        db.flush()

        endpoint = ApiEndpoint(
            project_id=project.id,
            name="健康检查",
            method="GET",
            path="/health",
        )
        db.add(endpoint)
        db.flush()

        case = test_case_model.TestCase(
            project_id=project.id,
            endpoint_id=endpoint.id,
            name="健康检查返回 200",
            category="functional",
            order_index=1,
            assertions=[{"type": "status_code", "operator": "eq", "expected": 200}],
        )
        db.add(case)
        db.flush()

        suite = suite_model.TestSuite(
            project_id=project.id,
            name="冒烟套件",
            description="部署后核心冒烟检查",
        )
        db.add(suite)
        db.flush()
        db.add(suite_model.SuiteCase(suite_id=suite.id, case_id=case.id, order_index=1))

        task = ExecutionTask(
            project_id=project.id,
            env_id=env.id,
            status="completed",
            trigger_source="webhook",
            total_count=2,
            passed_count=1,
            failed_count=1,
            duration_ms=420,
        )
        db.add(task)
        db.flush()

        db.add_all(
            [
                ExecutionLog(
                    task_id=task.id,
                    case_id=case.id,
                    case_name="健康检查返回 200",
                    status="passed",
                    request_snapshot={
                        "method": "GET",
                        "url": "https://paw.example.com/health",
                        "headers": {},
                        "params": {},
                        "body": None,
                    },
                    response_status=200,
                    response_time_ms=120,
                    response_body='{"status":"ok"}',
                    assertion_results=[{"passed": True, "message": "Passed"}],
                ),
                ExecutionLog(
                    task_id=task.id,
                    case_id=case.id,
                    case_name="宠物列表接口",
                    status="failed",
                    request_snapshot={
                        "method": "GET",
                        "url": "https://paw.example.com/api/pets",
                        "headers": {},
                        "params": {},
                        "body": None,
                    },
                    response_status=500,
                    response_time_ms=300,
                    response_body='{"detail":"db error"}',
                    assertion_results=[{"passed": False, "message": "Expected 200, got 500"}],
                ),
            ]
        )
        db.commit()
        return {
            "project_id": project.id,
            "env_id": env.id,
            "suite_id": suite.id,
            "task_id": task.id,
        }
    finally:
        db.close()


def test_webhook_polling_and_junit_bypass_jwt_with_valid_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """全站开启 AUTH_ENABLED=true 时，CI 仅凭 X-Webhook-Token 即可轮询任务并拉取 JUnit XML。"""
    session_factory = _create_test_session_factory()
    ids = _seed_project_data(session_factory)

    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "webhook_token", "ci-secret-token-2026")

    def _override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        client = TestClient(app)

        # 1. 普通 /api/tasks/{id} 在无 JWT 时被拦截
        res_jwt_blocked = client.get(f"/api/tasks/{ids['task_id']}")
        assert res_jwt_blocked.status_code == 401

        # 2. Webhook 轮询与 JUnit 接口缺少或错误 Token 时返回 401
        assert client.get(f"/api/webhook/tasks/{ids['task_id']}").status_code == 401
        assert (
            client.get(
                f"/api/webhook/tasks/{ids['task_id']}",
                headers={"X-Webhook-Token": "wrong-token"},
            ).status_code
            == 401
        )
        assert (
            client.get(
                f"/api/webhook/tasks/{ids['task_id']}/junit.xml",
                headers={"X-Webhook-Token": "wrong-token"},
            ).status_code
            == 401
        )

        # 3. 携带正确 X-Webhook-Token（无 JWT）可成功轮询任务状态
        headers = {"X-Webhook-Token": "ci-secret-token-2026"}
        res_status = client.get(f"/api/webhook/tasks/{ids['task_id']}", headers=headers)
        assert res_status.status_code == 200
        data = res_status.json()
        assert data["id"] == ids["task_id"]
        assert data["status"] == "completed"
        assert data["env_name"] == "prod"
        assert data["total_count"] == 2
        assert data["passed_count"] == 1
        assert data["failed_count"] == 1

        # 4. 携带正确 X-Webhook-Token 可下载标准 JUnit XML 报告
        res_junit = client.get(
            f"/api/webhook/tasks/{ids['task_id']}/junit.xml", headers=headers
        )
        assert res_junit.status_code == 200
        assert "application/xml" in res_junit.headers["content-type"]
        root = ET.fromstring(res_junit.text)
        assert root.tag == "testsuites"
        suite_el = root.find("testsuite")
        assert suite_el is not None
        assert suite_el.attrib["tests"] == "2"
        assert suite_el.attrib["failures"] == "1"

        # 5. 不存在的 task_id 返回 404
        assert client.get("/api/webhook/tasks/999999", headers=headers).status_code == 404
        assert (
            client.get("/api/webhook/tasks/999999/junit.xml", headers=headers).status_code
            == 404
        )
    finally:
        app.dependency_overrides.clear()


def test_webhook_trigger_supports_suite_ids_and_returns_503_when_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证未配置 WEBHOOK_TOKEN 时返回 503，且支持指定 suite_ids 触发冒烟回归。"""
    session_factory = _create_test_session_factory()
    ids = _seed_project_data(session_factory)

    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "webhook_token", "")
    # 屏蔽后台真实 HTTP 执行，仅验证排队逻辑
    monkeypatch.setattr("app.api.webhook.run_suites_execution_task", lambda *a, **kw: None)
    monkeypatch.setattr("app.api.webhook.run_execution_task", lambda *a, **kw: None)

    def _override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        client = TestClient(app)

        # 未配置 WEBHOOK_TOKEN -> 503
        res_503 = client.post(
            f"/api/webhook/trigger/{ids['project_id']}",
            headers={"X-Webhook-Token": "any"},
        )
        assert res_503.status_code == 503

        # 配置后触发指定 suite_ids -> 202
        monkeypatch.setattr(settings, "webhook_token", "ci-secret-token-2026")
        res_suite = client.post(
            f"/api/webhook/trigger/{ids['project_id']}",
            headers={"X-Webhook-Token": "ci-secret-token-2026"},
            json={"env_id": ids["env_id"], "suite_ids": [ids["suite_id"]]},
        )
        assert res_suite.status_code == 202
        body = res_suite.json()
        assert body["trigger_source"] == "webhook"
        assert body["total_count"] == 1
        assert "suite" in body["message"].lower()
    finally:
        app.dependency_overrides.clear()
