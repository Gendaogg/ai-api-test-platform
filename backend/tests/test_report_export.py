from datetime import datetime
import xml.etree.ElementTree as ET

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
from app.services.report_export import build_curl_command, build_junit_xml


def test_build_curl_command_merges_params_escapes_shell_and_masks_secrets() -> None:
    """验证 cURL 拼接 Query 参数、自动补 JSON 头、安全单引号转义并默认脱敏。"""
    snapshot = {
        "method": "POST",
        "url": "https://api.example.com/v1/users?source=web",
        "params": {"page": 2, "tag": "o'brien"},
        "headers": {
            "Authorization": "Bearer super_secret_token_1234567890",
            "X-Custom": "hello $HOME `whoami`",
        },
        "body": {"username": "o'brien", "password": "MyPassword123!"},
    }

    cmd = build_curl_command(snapshot)

    assert "curl -X POST" in cmd
    assert "source=web&page=2&tag=o%27brien" in cmd
    assert "Content-Type: application/json" in cmd
    # 验证凭据已脱敏，绝不泄露明文密码与完整 Token
    assert "MyPassword123!" not in cmd
    assert "super_secret_token_1234567890" not in cmd
    assert "Bearer supe****7890" in cmd
    assert '"password": "***"' in cmd
    # 验证 POSIX 单引号包裹，避免 $HOME / 反引号在 Shell 中被展开，且正确转义内部单引号
    assert "'X-Custom: hello $HOME `whoami`'" in cmd
    assert "'\"'\"'" in cmd or "'\\''" in cmd


def test_build_junit_xml_distinguishes_passed_failed_error_and_strips_control_chars() -> None:
    """验证标准 JUnit XML 区分 passed/failed/error、清洗非法 XML 控制字符且脱敏。"""
    task = {
        "id": 42,
        "project_id": 1,
        "env_id": 2,
        "status": "completed",
        "trigger_source": "webhook",
        "duration_ms": 1450,
        "created_at": datetime(2026, 12, 14, 18, 0, 0),
    }
    logs = [
        {
            "case_id": 1,
            "case_name": "登录成功",
            "status": "passed",
            "request_snapshot": {
                "method": "POST",
                "url": "http://127.0.0.1:8000/api/login",
                "headers": {},
                "params": {},
                "body": {"username": "alice", "password": "RAW_PASSWORD"},
            },
            "response_status": 200,
            "response_time_ms": 120,
            "response_body": '{"ok": true}',
            "assertion_results": [{"rule": {"type": "status_code", "operator": "eq", "expected": 200}, "actual": 200, "passed": True, "message": "Passed"}],
            "error_message": None,
        },
        {
            "case_id": 2,
            "case_name": "故障商品 <xml>&\"'测试",
            "status": "failed",
            "request_snapshot": {
                "method": "GET",
                "url": "http://127.0.0.1:8000/api/buggy-item",
                "headers": {"Authorization": "Bearer RAW_LEAK_TOKEN_9999999999"},
                "params": {},
                "body": None,
            },
            "response_status": 500,
            "response_time_ms": 330,
            "response_body": '{"detail": "NPE\x00\x07<boom>", "access_token": "LEAK_BODY_TOK"}',
            "assertion_results": [
                {
                    "rule": {"type": "status_code", "operator": "eq", "expected": 200},
                    "actual": 500,
                    "passed": False,
                    "message": "Expected 200, got 500",
                }
            ],
            "error_message": None,
        },
        {
            "case_id": 3,
            "case_name": "网络超时用例",
            "status": "error",
            "request_snapshot": {
                "method": "GET",
                "url": "http://127.0.0.1:8000/api/slow",
                "headers": {},
                "params": {},
                "body": None,
            },
            "response_status": None,
            "response_time_ms": 1000,
            "response_body": None,
            "assertion_results": [],
            "error_message": "ConnectTimeout: timed out\x1b[31m",
        },
    ]

    xml_str = build_junit_xml(task=task, logs=logs, project_name="演示项目")
    assert xml_str.startswith("<?xml version='1.0' encoding='utf-8'?>") or xml_str.startswith(
        '<?xml version="1.0" encoding="utf-8"?>'
    )

    # 必须能被标准 XML 解析器无报错解析
    root = ET.fromstring(xml_str)
    assert root.tag == "testsuites"
    assert root.attrib["tests"] == "3"
    assert root.attrib["failures"] == "1"
    assert root.attrib["errors"] == "1"
    assert root.attrib["time"] == "1.450"

    suite = root.find("testsuite")
    assert suite is not None
    assert suite.attrib["name"] == "演示项目 - Task #42"
    assert suite.attrib["timestamp"] == "2026-12-14T18:00:00"

    cases = suite.findall("testcase")
    assert len(cases) == 3

    # 第 1 条 passed 无 failure/error 子节点
    assert cases[0].find("failure") is None and cases[0].find("error") is None
    assert cases[0].attrib["classname"] == "POST /api/login"

    # 第 2 条 failed 带 <failure> 及脱敏 cURL
    failure = cases[1].find("failure")
    assert failure is not None
    assert "Expected 200, got 500" in failure.attrib["message"]
    assert "curl -X GET" in (failure.text or "")
    assert "RAW_LEAK_TOKEN_9999999999" not in xml_str
    assert "LEAK_BODY_TOK" not in xml_str
    assert "RAW_PASSWORD" not in xml_str

    # 第 3 条 error 带 <error>
    err = cases[2].find("error")
    assert err is not None
    assert "ConnectTimeout" in err.attrib["message"]


def test_junit_xml_endpoint_returns_downloadable_xml_and_404_when_missing() -> None:
    """验证 GET /api/tasks/{task_id}/junit.xml 接口返回标准 XML 附件与 404 兜底。"""
    mem_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=mem_engine)
    TestSession = sessionmaker(bind=mem_engine, autoflush=False, autocommit=False)

    with TestSession() as db:
        project = Project(name="CI 演示项目")
        db.add(project)
        db.flush()
        env = Environment(project_id=project.id, name="ci", base_url="http://127.0.0.1:8000", variables={})
        ep = ApiEndpoint(project_id=project.id, name="health", method="GET", path="/health")
        db.add_all([env, ep])
        db.flush()
        tc = test_case_model.TestCase(project_id=project.id, endpoint_id=ep.id, name="健康检查")
        db.add(tc)
        db.flush()
        task = ExecutionTask(
            project_id=project.id,
            env_id=env.id,
            status="completed",
            trigger_source="webhook",
            total_count=1,
            passed_count=1,
            failed_count=0,
            duration_ms=55,
        )
        db.add(task)
        db.flush()
        db.add(
            ExecutionLog(
                task_id=task.id,
                case_id=tc.id,
                case_name="健康检查",
                status="passed",
                request_snapshot={"method": "GET", "url": "http://127.0.0.1:8000/health", "headers": {}, "params": {}, "body": None},
                response_status=200,
                response_time_ms=55,
                response_body='{"status":"ok"}',
                assertion_results=[],
            )
        )
        db.commit()
        task_id = task.id

    def _override_get_db():
        session = TestSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        client = TestClient(app)
        resp = client.get(f"/api/tasks/{task_id}/junit.xml")
        assert resp.status_code == 200
        assert "application/xml" in resp.headers["content-type"]
        assert f'filename="task-{task_id}-junit.xml"' in resp.headers["content-disposition"]
        parsed = ET.fromstring(resp.text)
        assert parsed.attrib["tests"] == "1"
        assert parsed.attrib["failures"] == "0"

        missing = client.get("/api/tasks/999999/junit.xml")
        assert missing.status_code == 404
    finally:
        app.dependency_overrides.pop(get_db, None)
        mem_engine.dispose()
