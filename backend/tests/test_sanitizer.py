from datetime import datetime, timedelta
import json
from types import SimpleNamespace
from typing import Any

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.engine.sanitizer import (
    classify_sensitive_key,
    mask_header_value,
    sanitize_assertion_results,
    sanitize_data,
    sanitize_request_snapshot,
    sanitize_response_body,
    sanitize_text_secrets,
    sanitize_url,
)
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.execution import ExecutionLog, ExecutionTask
from app.models.project import Project
from app.models import test_case as test_case_model
from app.services.ai_service import diagnose_failed_log, probe_endpoint_sample
from app.services.runner_service import recover_zombie_tasks


def test_classify_sensitive_key_precision_without_false_positives() -> None:
    """准确识别密码/密钥/令牌键，不误杀元信息或普通业务字段。"""
    assert classify_sensitive_key("password") == "full"
    assert classify_sensitive_key("old_password") == "full"
    assert classify_sensitive_key("clientSecret") == "full"
    assert classify_sensitive_key("private_key") == "full"
    assert classify_sensitive_key("access_token") == "token"
    assert classify_sensitive_key("api_key") == "token"
    assert classify_sensitive_key("SESSION_ID") == "token"
    assert classify_sensitive_key("X-Sign") == "token"

    # 非敏感字段和元信息字段不应被误伤
    for safe_key in (
        "username",
        "email",
        "order_id",
        "token_type",
        "token_expires_at",
        "set_cookie_names",
        "password_min_length",
        "monkey",
        "author",
    ):
        assert classify_sensitive_key(safe_key) is None


def test_mask_headers_and_url_preserve_debugging_semantics() -> None:
    """保留 Authorization 方案名、空 Token 提示与 Set-Cookie 安全属性，隐藏凭据值。"""
    long_jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig9999"
    assert mask_header_value("Authorization", f"Bearer {long_jwt}") == "Bearer eyJh****9999"
    assert mask_header_value("Authorization", "Bearer short_tok") == "Bearer ***"
    assert mask_header_value("Authorization", "Bearer ") == "Bearer "
    assert mask_header_value("Authorization", "Basic YWRtaW46MTIzNDU2Nzg5MDEyMzQ1Njc4OTA=") == "Basic ***"
    assert mask_header_value("Cookie", "SESSION_ID=secret123; theme=dark") == "SESSION_ID=***; theme=***"
    assert (
        mask_header_value("Set-Cookie", "SESSION_ID=secret123; Path=/; HttpOnly; Secure")
        == "SESSION_ID=***; Path=/; HttpOnly; Secure"
    )
    assert mask_header_value("X-Trace-Id", "trace-2026") == "trace-2026"

    assert (
        sanitize_url("https://api.example.com/v1/orders?api_key=sk_live_secret&page=2")
        == "https://api.example.com/v1/orders?api_key=%2A%2A%2A&page=2"
    )
    assert sanitize_url("https://api.example.com/v1/orders?page=2") == "https://api.example.com/v1/orders?page=2"


def test_sanitize_snapshot_response_body_and_truncated_text() -> None:
    """覆盖嵌套 JSON 脱敏、保留空串/None、截断 JSON 与报错消息正则兜底脱敏。"""
    snapshot = {
        "method": "POST",
        "url": "https://api.example.com/login?token=tok_secret",
        "headers": {
            "Authorization": "Bearer secret_token_value_123456",
            "Content-Type": "application/json",
        },
        "params": {"api_key": "k_123", "env": "dev"},
        "body": {
            "username": "alice",
            "password": "MySuperSecretPassword!",
            "empty_pwd": "",
            "nested": [{"client_secret": "s_999", "token_type": "Bearer"}],
        },
    }
    safe_snap = sanitize_request_snapshot(snapshot)
    assert safe_snap["headers"]["Authorization"] == "Bearer secr****3456"
    assert safe_snap["headers"]["Content-Type"] == "application/json"
    assert safe_snap["params"] == {"api_key": "***", "env": "dev"}
    assert safe_snap["body"]["username"] == "alice"
    assert safe_snap["body"]["password"] == "***"
    assert safe_snap["body"]["empty_pwd"] == ""
    assert safe_snap["body"]["nested"] == [{"client_secret": "***", "token_type": "Bearer"}]
    # 确保原字典未被原地篡改
    assert snapshot["body"]["password"] == "MySuperSecretPassword!"

    # 合法 JSON 响应体精确脱敏
    resp_json = json.dumps({"user": "alice", "access_token": "tok_12345", "token_type": "Bearer"})
    safe_resp = json.loads(sanitize_response_body(resp_json) or "{}")
    assert safe_resp == {"user": "alice", "access_token": "***", "token_type": "Bearer"}

    # 被截断的非完整 JSON 与异常文本走正则兜底脱敏
    truncated = '{"user": "alice", "password": "plain_password_999", "extra": "cut...\n... [truncated]'
    safe_trunc = sanitize_response_body(truncated) or ""
    assert "plain_password_999" not in safe_trunc
    assert '"password": "***"' in safe_trunc

    err_msg = "ConnectTimeout on https://api.local/pay?api_key=sk_top_secret with Bearer super_secret_jwt_001"
    safe_err = sanitize_text_secrets(err_msg) or ""
    assert "sk_top_secret" not in safe_err
    assert "super_secret_jwt_001" not in safe_err


def test_sanitize_assertion_results_keeps_regex_and_masks_cookie_actual() -> None:
    """敏感断言的 actual 脱敏，但 regex/exists 规则本身保留可读。"""
    results = [
        {
            "rule": {"type": "cookie", "expression": "SESSION_ID", "operator": "regex", "expected": r"^sess_\w+$"},
            "actual": "sess_top_secret",
            "passed": True,
            "message": "Passed",
        },
        {
            "rule": {"type": "jsonpath", "expression": "$.data.access_token", "operator": "eq", "expected": "tok_abc"},
            "actual": "tok_xyz",
            "passed": False,
            "message": "Expected 'tok_abc', got 'tok_xyz'",
        },
    ]
    safe = sanitize_assertion_results(results)
    assert safe[0]["rule"]["expected"] == r"^sess_\w+$"
    assert safe[0]["actual"] == "***"
    assert safe[1]["rule"]["expected"] == "***"
    assert safe[1]["actual"] == "***"


def test_ai_diagnose_and_probe_never_leak_secrets_to_external_llm() -> None:
    """纵深防御：即使历史日志未脱敏，调用 AI 诊断与白盒探针时也绝不向外发明文凭据。"""
    recorded_prompts: list[str] = []

    class _FakeLLM:
        def __init__(self) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self._create)
            )

        def _create(self, **kwargs: Any) -> Any:
            recorded_prompts.append(kwargs["messages"][1]["content"])
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="### ① 核心失败原因推测\n模拟诊断"))]
            )

    # 1. 模拟旧版未脱敏历史日志送入 AI 诊断
    legacy_log = {
        "case_name": "历史未脱敏失败日志",
        "status": "failed",
        "request_snapshot": {
            "method": "POST",
            "url": "https://api.example.com/login?api_key=LEAK_URL_KEY",
            "headers": {"Authorization": "Bearer LEAK_BEARER_TOKEN_1234567890", "Cookie": "SESSION_ID=LEAK_COOKIE"},
            "body": {"username": "alice", "password": "LEAK_PASSWORD"},
        },
        "response_status": 500,
        "response_body": '{"error": "boom", "access_token": "LEAK_RESP_TOKEN"}',
        "assertion_results": [],
        "error_message": None,
    }
    diagnose_failed_log(log_context=legacy_log, client=_FakeLLM(), model="fake-model")

    sent = recorded_prompts[0]
    for secret in ("LEAK_URL_KEY", "LEAK_BEARER_TOKEN_1234567890", "LEAK_COOKIE", "LEAK_PASSWORD", "LEAK_RESP_TOKEN"):
        assert secret not in sent
    assert "alice" in sent

    # 2. 探针采样返回含真实 access_token 的响应时，仅保留字段名结构而脱敏值
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=200,
            json={"id": "u-1", "access_token": "LIVE_JWT_SECRET_VALUE", "token_type": "Bearer"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_http:
        sample = probe_endpoint_sample(
            base_url="http://mock.local",
            endpoint_info={"method": "POST", "path": "/api/login"},
            client=mock_http,
        )
    assert sample["ok"] is True
    assert sample["response_body_sample"]["access_token"] != "LIVE_JWT_SECRET_VALUE"
    assert sample["response_body_sample"]["token_type"] == "Bearer"
    assert "LIVE_JWT_SECRET_VALUE" not in json.dumps(sample)


def test_recover_zombie_tasks_marks_interrupted_tasks_failed_and_preserves_partial_counts() -> None:
    """服务重启自愈：仅修复 pending/running 僵尸任务并保留已落库进度，不动已完成任务。"""
    mem_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=mem_engine)
    TestSession = sessionmaker(bind=mem_engine, autoflush=False, autocommit=False)

    with TestSession() as db:
        project = Project(name="自愈测试项目")
        db.add(project)
        db.flush()

        env = Environment(project_id=project.id, name="local", base_url="http://127.0.0.1:8000", variables={})
        ep = ApiEndpoint(project_id=project.id, name="ping", method="GET", path="/ping")
        db.add_all([env, ep])
        db.flush()

        tc = test_case_model.TestCase(project_id=project.id, endpoint_id=ep.id, name="心跳用例")
        db.add(tc)
        db.flush()

        early_time = datetime.now() - timedelta(seconds=30)
        pending_task = ExecutionTask(
            project_id=project.id,
            env_id=env.id,
            status="pending",
            total_count=3,
            created_at=early_time,
        )
        running_task = ExecutionTask(
            project_id=project.id,
            env_id=env.id,
            status="running",
            total_count=3,
            created_at=early_time,
        )
        completed_task = ExecutionTask(
            project_id=project.id,
            env_id=env.id,
            status="completed",
            total_count=1,
            passed_count=1,
            failed_count=0,
            duration_ms=120,
            created_at=early_time,
            finished_at=early_time + timedelta(seconds=1),
        )
        db.add_all([pending_task, running_task, completed_task])
        db.flush()

        # running 任务重启前已落库 1 通过 + 1 失败
        db.add_all(
            [
                ExecutionLog(
                    task_id=running_task.id,
                    case_id=tc.id,
                    case_name="步骤1",
                    status="passed",
                    request_snapshot={},
                ),
                ExecutionLog(
                    task_id=running_task.id,
                    case_id=tc.id,
                    case_name="步骤2",
                    status="failed",
                    request_snapshot={},
                ),
            ]
        )
        db.commit()

        recovered = recover_zombie_tasks(db=db)
        assert recovered == 2

        db.refresh(pending_task)
        db.refresh(running_task)
        db.refresh(completed_task)

        assert pending_task.status == "failed"
        assert pending_task.finished_at is not None
        assert pending_task.passed_count == 0
        assert pending_task.failed_count == 0

        assert running_task.status == "failed"
        assert running_task.finished_at is not None
        assert running_task.passed_count == 1
        assert running_task.failed_count == 1
        assert running_task.duration_ms > 0

        # 已完成任务丝毫不受影响
        assert completed_task.status == "completed"
        assert completed_task.passed_count == 1
        assert completed_task.duration_ms == 120

        # 幂等验证：再次调用应返回 0
        assert recover_zombie_tasks(db=db) == 0

    mem_engine.dispose()
