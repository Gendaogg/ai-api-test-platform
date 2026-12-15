from datetime import datetime, timedelta
import json
from pathlib import Path

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.security import (
    AuthError,
    SSRFBlockedError,
    SlidingWindowRateLimiter,
    ai_rate_limiter,
    create_access_token,
    decode_access_token,
    hash_password,
    validate_outbound_url,
    verify_password,
)
from app.main import app
from app.models import test_case as test_case_model
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.execution import ExecutionLog, ExecutionTask
from app.models.project import Project
from app.services.alert_service import (
    build_dingtalk_payload,
    build_feishu_payload,
    send_task_alert,
    should_dispatch_alert,
)


def _create_isolated_db():
    mem_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=mem_engine)
    SessionCls = sessionmaker(bind=mem_engine, autoflush=False, autocommit=False)
    return mem_engine, SessionCls


def test_password_hash_jwt_ssrf_and_sliding_window_rate_limiter() -> None:
    """8.3 核心安全原语：PBKDF2 密码哈希、HS256 JWT、SSRF 拦截（含阿里云元数据与 DNS 重绑定）与滑动窗口限流。"""
    # 1. PBKDF2 密码哈希与校验
    hashed = hash_password("StrongPass!123")
    assert hashed.startswith("pbkdf2_sha256$")
    assert verify_password("StrongPass!123", hashed) is True
    assert verify_password("WrongPass", hashed) is False

    # 2. HS256 JWT 签发、验证、篡改与过期拦截
    secret = "unit_test_jwt_secret_key_999"
    tok = create_access_token({"sub": "1", "username": "alice", "role": "admin"}, secret=secret, expire_minutes=5)
    claims = decode_access_token(tok, secret)
    assert claims["username"] == "alice" and claims["role"] == "admin"

    with pytest.raises(AuthError):
        decode_access_token(tok + "tampered", secret)
    with pytest.raises(AuthError):
        decode_access_token(tok, "wrong_secret")

    # 3. SSRF 防护：拦截非 HTTP 协议、AWS/阿里云/GCP 元数据及 DNS 解析到元数据的域名
    for bad_url in (
        "file:///etc/passwd",
        "gopher://127.0.0.1:6379/_INFO",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.100.100.200/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
    ):
        with pytest.raises(SSRFBlockedError):
            validate_outbound_url(bad_url)

    with pytest.raises(SSRFBlockedError):
        validate_outbound_url(
            "http://evil-rebind.test/api",
            dns_resolver=lambda _h: ["169.254.169.254"],
        )

    # 开启内网拦截时拒绝私有 IP，但放行白名单主机
    with pytest.raises(SSRFBlockedError):
        validate_outbound_url(
            "http://192.168.1.50:8080/api",
            block_private_ips=True,
            allowed_hosts="127.0.0.1,localhost",
        )
    assert (
        validate_outbound_url(
            "http://127.0.0.1:8000/api/mock-target/login",
            block_private_ips=True,
            allowed_hosts="127.0.0.1,localhost",
        )
        == "http://127.0.0.1:8000/api/mock-target/login"
    )

    # 4. 滑动窗口限流
    limiter = SlidingWindowRateLimiter()
    assert limiter.check_and_record("k1", limit=2, window_seconds=60.0, now=100.0)[0] is True
    assert limiter.check_and_record("k1", limit=2, window_seconds=60.0, now=110.0)[0] is True
    allowed, retry_after = limiter.check_and_record("k1", limit=2, window_seconds=60.0, now=120.0)
    assert allowed is False and retry_after >= 40
    # 超过 60s 窗口后自动恢复放行
    assert limiter.check_and_record("k1", limit=2, window_seconds=60.0, now=161.0)[0] is True


def test_alert_service_feishu_dingtalk_and_ssrf_guard() -> None:
    """8.1 告警服务：验证飞书卡片、钉钉 Markdown、阈值触发逻辑与 SSRF 防护。"""
    assert should_dispatch_alert(
        passed_count=10, total_count=10, failed_count=0, task_status="completed", alert_on_failure_only=True
    ) is False
    assert should_dispatch_alert(
        passed_count=8, total_count=10, failed_count=2, task_status="completed", alert_on_failure_only=True
    ) is True

    summary = {"id": 7, "status": "completed", "total_count": 5, "passed_count": 4, "failed_count": 1, "duration_ms": 380}
    feishu = build_feishu_payload(summary, ["故障商品接口"], job_name="早班巡检")
    assert feishu["msg_type"] == "interactive"
    assert feishu["card"]["header"]["template"] == "red"

    ding = build_dingtalk_payload(summary, ["故障商品接口"], job_name="早班巡检")
    assert ding["msgtype"] == "markdown"
    assert "故障商品接口" in ding["markdown"]["text"]

    sent_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(status_code=200, json={"StatusCode": 0})

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_http:
        res = send_task_alert(
            channel="feishu",
            webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/demo",
            task_summary=summary,
            failed_cases=["故障商品接口"],
            job_name="早班巡检",
            client=mock_http,
        )
    assert res["sent"] is True and res["status_code"] == 200
    assert len(sent_payloads) == 1

    # 告警 Webhook 填云元数据地址必须被 SSRF 拦截
    blocked = send_task_alert(
        channel="feishu",
        webhook_url="http://169.254.169.254/latest/meta-data/",
        task_summary=summary,
    )
    assert blocked["sent"] is False
    assert "SSRF" in (blocked["error"] or "")


def test_dashboard_report_diff_and_schedules_endpoints() -> None:
    """8.1 & 8.2 端到端接口：质量大盘统计、历史报告 Diff 对比与定时巡检 CRUD/校验。"""
    mem_engine, TestSession = _create_isolated_db()
    with TestSession() as db:
        project = Project(name="治理测试项目")
        db.add(project)
        db.flush()
        env = Environment(project_id=project.id, name="staging", base_url="http://127.0.0.1:8000", variables={})
        ep1 = ApiEndpoint(project_id=project.id, name="登录", method="POST", path="/api/login")
        ep2 = ApiEndpoint(project_id=project.id, name="订单", method="GET", path="/api/orders")
        ep3 = ApiEndpoint(project_id=project.id, name="未覆盖接口", method="DELETE", path="/api/unused")
        db.add_all([env, ep1, ep2, ep3])
        db.flush()

        c1 = test_case_model.TestCase(
            project_id=project.id, endpoint_id=ep1.id, name="登录正向", category="functional", is_ai_generated=True
        )
        c2 = test_case_model.TestCase(
            project_id=project.id, endpoint_id=ep2.id, name="订单越权", category="security", is_ai_generated=True
        )
        db.add_all([c1, c2])
        db.flush()

        t_old = ExecutionTask(
            project_id=project.id,
            env_id=env.id,
            status="completed",
            total_count=2,
            passed_count=1,
            failed_count=1,
            duration_ms=300,
            created_at=datetime.now() - timedelta(days=1),
        )
        t_new = ExecutionTask(
            project_id=project.id,
            env_id=env.id,
            status="completed",
            total_count=2,
            passed_count=1,
            failed_count=1,
            duration_ms=650,
            created_at=datetime.now(),
        )
        db.add_all([t_old, t_new])
        db.flush()

        # 旧任务：c1 passed (100ms), c2 failed (150ms)
        # 新任务：c1 failed (400ms -> 新增失败 + 耗时劣化!), c2 passed (120ms -> 已修复!)
        db.add_all(
            [
                ExecutionLog(
                    task_id=t_old.id, case_id=c1.id, case_name=c1.name, status="passed",
                    request_snapshot={}, response_status=200, response_time_ms=100,
                ),
                ExecutionLog(
                    task_id=t_old.id, case_id=c2.id, case_name=c2.name, status="failed",
                    request_snapshot={}, response_status=500, response_time_ms=150,
                ),
                ExecutionLog(
                    task_id=t_new.id, case_id=c1.id, case_name=c1.name, status="failed",
                    request_snapshot={}, response_status=500, response_time_ms=400,
                ),
                ExecutionLog(
                    task_id=t_new.id, case_id=c2.id, case_name=c2.name, status="passed",
                    request_snapshot={}, response_status=200, response_time_ms=120,
                ),
            ]
        )
        db.commit()
        pid, env_id, old_id, new_id = project.id, env.id, t_old.id, t_new.id

    def _override_get_db():
        s = TestSession()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        client = TestClient(app)

        # 1. 质量大盘验证
        dash = client.get(f"/api/projects/{pid}/dashboard", params={"days": 14})
        assert dash.status_code == 200
        d = dash.json()
        assert d["overview"]["total_endpoints"] == 3
        assert d["overview"]["covered_endpoints"] == 2
        assert d["overview"]["security_covered_endpoints"] == 1
        assert d["overview"]["ai_case_ratio"] == 100.0
        assert len(d["uncovered_endpoints"]) == 1
        assert d["uncovered_endpoints"][0]["path"] == "/api/unused"
        assert d["slow_endpoints"][0]["p95_ms"] == 400

        # 2. 历史报告 Diff 验证
        diff = client.get("/api/tasks/diff", params={"base_task_id": old_id, "target_task_id": new_id})
        assert diff.status_code == 200
        dj = diff.json()
        assert dj["summary"]["new_failure_count"] == 1
        assert dj["summary"]["fixed_count"] == 1
        assert dj["summary"]["latency_regression_count"] == 1
        assert dj["new_failures"][0]["case_name"] == "登录正向"
        assert dj["fixed_cases"][0]["case_name"] == "订单越权"

        # 3. 定时巡检 CRUD 与非法 Cron / SSRF 校验
        bad_cron = client.post(
            f"/api/projects/{pid}/schedules",
            json={"env_id": env_id, "name": "坏Cron", "cron_expr": "99 * * * *"},
        )
        assert bad_cron.status_code == 422

        bad_ssrf = client.post(
            f"/api/projects/{pid}/schedules",
            json={
                "env_id": env_id,
                "name": "SSRF告警",
                "cron_expr": "*/30 * * * *",
                "alert_channel": "feishu",
                "alert_webhook_url": "http://169.254.169.254/latest/meta-data/",
            },
        )
        assert bad_ssrf.status_code == 400

        ok_job = client.post(
            f"/api/projects/{pid}/schedules",
            json={
                "env_id": env_id,
                "name": "早班巡检",
                "cron_expr": "0 9 * * *",
                "alert_channel": "none",
            },
        )
        assert ok_job.status_code == 201
        job_id = ok_job.json()["id"]
        assert len(client.get(f"/api/projects/{pid}/schedules").json()) == 1
        assert client.delete(f"/api/schedules/{job_id}").status_code == 204
    finally:
        app.dependency_overrides.pop(get_db, None)
        mem_engine.dispose()


def test_auth_rbac_and_guest_ai_rate_limit_middleware(monkeypatch: pytest.MonkeyPatch) -> None:
    """8.3 全站 JWT 鉴权中间件、viewer 只读 RBAC 隔离与访客 AI 滑动窗口限流。"""
    mem_engine, TestSession = _create_isolated_db()
    ai_rate_limiter.reset()
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "auth_guest_demo_enabled", True)
    monkeypatch.setattr(settings, "jwt_secret_key", "ci_test_jwt_secret_key_for_phase8")
    monkeypatch.setattr(settings, "guest_ai_rate_limit_per_minute", 2)

    def _override_get_db():
        s = TestSession()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        client = TestClient(app)

        # 未登录访问业务接口返回 401；健康检查与认证状态接口公开放行
        assert client.get("/health").status_code == 200
        assert client.get("/api/auth/status").json()["auth_enabled"] is True
        assert client.get("/api/projects").status_code == 401

        # 首个注册用户自动获得 admin 角色，第二个获得 qa 角色
        reg1 = client.post("/api/auth/register", json={"username": "admin_u", "password": "Password123"})
        assert reg1.status_code == 201
        assert reg1.json()["user"]["role"] == "admin"
        admin_token = reg1.json()["access_token"]

        reg2 = client.post("/api/auth/register", json={"username": "qa_u", "password": "Password123"})
        assert reg2.status_code == 201
        assert reg2.json()["user"]["role"] == "qa"

        # 管理员创建项目成功
        proj_resp = client.post(
            "/api/projects",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"name": "权限测试项目"},
        )
        assert proj_resp.status_code == 201

        # 访客登录拿到 viewer 角色：允许读项目，禁止创建项目（403）
        guest_token = client.post("/api/auth/guest").json()["access_token"]
        guest_headers = {"Authorization": f"Bearer {guest_token}"}
        assert client.get("/api/projects", headers=guest_headers).status_code == 200
        assert (
            client.post("/api/projects", headers=guest_headers, json={"name": "越权新建"}).status_code
            == 403
        )

        # 访客 AI 限流（上限 2 次/分钟）：前 2 次放行进入路由（404），第 3 次直接 429 拦截
        assert client.post("/api/tasks/999/ai-summary", headers=guest_headers).status_code == 404
        assert client.post("/api/tasks/999/ai-summary", headers=guest_headers).status_code == 404
        limited = client.post("/api/tasks/999/ai-summary", headers=guest_headers)
        assert limited.status_code == 429
        assert "Retry-After" in limited.headers
    finally:
        ai_rate_limiter.reset()
        app.dependency_overrides.pop(get_db, None)
        mem_engine.dispose()


def test_alembic_upgrade_and_downgrade_migrations(tmp_path: Path) -> None:
    """8.3 Alembic 迁移验证：在全新 SQLite 库上验证 upgrade head -> downgrade base -> upgrade head 全流程。"""
    db_file = tmp_path / "alembic_test.db"
    db_url = f"sqlite:///{db_file}"
    backend_dir = Path(__file__).resolve().parents[1]

    cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    alembic_command.upgrade(cfg, "head")
    eng = create_engine(db_url)
    tables_after_up = set(inspect(eng).get_table_names())
    expected_tables = {
        "projects",
        "environments",
        "api_endpoints",
        "test_cases",
        "test_suites",
        "suite_cases",
        "execution_tasks",
        "execution_logs",
        "scheduled_jobs",
        "users",
        "alembic_version",
    }
    assert expected_tables.issubset(tables_after_up)
    eng.dispose()

    alembic_command.downgrade(cfg, "base")
    eng2 = create_engine(db_url)
    tables_after_down = set(inspect(eng2).get_table_names())
    assert "projects" not in tables_after_down
    assert "users" not in tables_after_down
    eng2.dispose()

    alembic_command.upgrade(cfg, "head")
