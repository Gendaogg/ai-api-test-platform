import json
import threading
import time

from fastapi.testclient import TestClient
import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.engine.executor import CaseSpec, SuiteSpec, run_suites_concurrently
from app.engine.lineage import CaseLineageInput, analyze_case_lineage
from app.main import app
from app.models import test_case as test_case_model
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.project import Project


def test_run_suites_concurrently_isolates_context_and_preserves_order() -> None:
    """套件级并发执行：两个不同角色套件并发跑，互不污染 token 变量且结果顺序确定。"""
    active_threads: set[int] = set()

    def make_client() -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            active_threads.add(threading.get_ident())
            if request.url.path == "/api/login":
                body = json.loads(request.content.decode("utf-8"))
                role = body["role"]
                # 稍微 sleep 拉开时序，验证两套件交错执行也不串变量
                time.sleep(0.03)
                return httpx.Response(
                    status_code=200,
                    json={"token": f"tok_{role}_secret_1234567890", "role": role},
                )
            if request.url.path == "/api/me":
                auth = request.headers.get("Authorization", "")
                expected_role = request.url.params.get("expect")
                if auth == f"Bearer tok_{expected_role}_secret_1234567890":
                    return httpx.Response(status_code=200, json={"role": expected_role})
                return httpx.Response(status_code=401, json={"error": "wrong token"})
            return httpx.Response(status_code=404)

        return httpx.Client(transport=httpx.MockTransport(handler))

    def _build_role_suite(sid: int, role: str) -> SuiteSpec:
        return SuiteSpec(
            suite_id=sid,
            suite_name=f"{role}-suite",
            suite_vars={"role": role},
            cases=[
                CaseSpec(
                    case_id=sid * 10 + 1,
                    case_name=f"{role} 登录",
                    method="POST",
                    path="/api/login",
                    body={"role": "{{role}}"},
                    extractors=[{"var_name": "token", "source": "body", "expression": "$.token"}],
                    assertions=[{"type": "status_code", "operator": "eq", "expected": 200}],
                ),
                CaseSpec(
                    case_id=sid * 10 + 2,
                    case_name=f"{role} 查个人资料",
                    method="GET",
                    path="/api/me",
                    params={"expect": "{{role}}"},
                    headers={"Authorization": "Bearer {{token}}"},
                    assertions=[
                        {"type": "status_code", "operator": "eq", "expected": 200},
                        {"type": "jsonpath", "expression": "$.role", "operator": "eq", "expected": "{{role}}"},
                    ],
                ),
            ],
        )

    results = run_suites_concurrently(
        base_url="http://mock.local",
        suites=[_build_role_suite(1, "admin"), _build_role_suite(2, "guest")],
        env_vars={"role": "default_env_role"},
        max_concurrency=2,
        client_factory=make_client,
    )

    assert [r.suite_id for r in results] == [1, 2]
    assert all(c.status == "passed" for r in results for c in r.results)
    # 确认确实启用了多线程并发执行
    assert len(active_threads) >= 2


def test_lineage_detects_order_violation_missing_var_and_stable_topological_sort() -> None:
    """血缘分析精准检测顺序倒置、缺失变量、函数变量引用，并生成稳定拓扑排序。"""
    cases = [
        CaseLineageInput(
            case_id=10,
            case_name="健康检查（独立）",
            order_index=5,
            path="/health",
        ),
        CaseLineageInput(
            case_id=20,
            case_name="查询订单（排在登录前面导致乱序）",
            order_index=10,
            path="/api/orders/{{oid}}",
            headers={
                "Authorization": "Bearer {{token}}",
                "X-Sign": "{{$hmac_sha256(api_secret, token)}}",
            },
            assertions=[{"type": "jsonpath", "expression": "$.owner", "operator": "eq", "expected": "{{ghost_var}}"}],
        ),
        CaseLineageInput(
            case_id=30,
            case_name="创建订单",
            order_index=20,
            path="/api/orders",
            headers={"Authorization": "Bearer {{token}}"},
            extractors=[{"var_name": "oid", "source": "body", "expression": "$.id"}],
        ),
        CaseLineageInput(
            case_id=40,
            case_name="用户登录",
            order_index=30,
            path="/api/login",
            body={"username": "{{username}}", "password": "{{password}}"},
            extractors=[{"var_name": "token", "source": "body", "expression": "$.token"}],
        ),
    ]

    report = analyze_case_lineage(cases, env_var_names={"username", "password", "api_secret"})

    assert report["has_cycle"] is False
    assert report["needs_reorder"] is True

    issue_types = {(i["issue_type"], i["var_name"]) for i in report["issues"]}
    assert ("order_violation", "token") in issue_types
    assert ("order_violation", "oid") in issue_types
    assert ("missing_producer", "ghost_var") in issue_types
    # api_secret 在环境变量中存在，不应误报缺失
    assert ("missing_producer", "api_secret") not in issue_types

    # 拓扑排序：独立用例 10 保持在最前，链式顺序修正为 40(登录) -> 30(创建订单) -> 20(查询订单)
    suggested_ids = [item["case_id"] for item in report["suggested_order"]]
    assert suggested_ids == [10, 40, 30, 20]


def test_lineage_detects_circular_dependency() -> None:
    """循环依赖时优雅标记 has_cycle=True 且不死循环。"""
    cases = [
        CaseLineageInput(
            case_id=1,
            case_name="A",
            order_index=10,
            path="/a/{{b_id}}",
            extractors=[{"var_name": "a_id", "source": "body", "expression": "$.id"}],
        ),
        CaseLineageInput(
            case_id=2,
            case_name="B",
            order_index=20,
            path="/b/{{a_id}}",
            extractors=[{"var_name": "b_id", "source": "body", "expression": "$.id"}],
        ),
    ]
    report = analyze_case_lineage(cases)
    assert report["has_cycle"] is True
    assert any(i["issue_type"] == "cycle" for i in report["issues"])


def test_suites_crud_and_lineage_apply_order_endpoints() -> None:
    """端到端验证测试套件 CRUD、血缘查询与一键拓扑排序写库接口。"""
    mem_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=mem_engine)
    TestSession = sessionmaker(bind=mem_engine, autoflush=False, autocommit=False)

    with TestSession() as db:
        project = Project(name="套件测试项目")
        db.add(project)
        db.flush()
        env = Environment(
            project_id=project.id,
            name="local",
            base_url="http://127.0.0.1:8000",
            variables={"username": "u1"},
        )
        ep_login = ApiEndpoint(project_id=project.id, name="登录", method="POST", path="/login")
        ep_order = ApiEndpoint(project_id=project.id, name="订单", method="GET", path="/orders/{{oid}}")
        db.add_all([env, ep_login, ep_order])
        db.flush()

        # 故意把查订单排在登录之前
        c_order = test_case_model.TestCase(
            project_id=project.id,
            endpoint_id=ep_order.id,
            name="查订单",
            order_index=10,
            request_headers={"Authorization": "Bearer {{token}}"},
        )
        c_login = test_case_model.TestCase(
            project_id=project.id,
            endpoint_id=ep_login.id,
            name="登录",
            order_index=20,
            request_body={"username": "{{username}}"},
            extractors=[
                {"var_name": "token", "source": "body", "expression": "$.token"},
                {"var_name": "oid", "source": "body", "expression": "$.oid"},
            ],
        )
        db.add_all([c_order, c_login])
        db.commit()
        pid, env_id, cid_order, cid_login = project.id, env.id, c_order.id, c_login.id

    def _override_get_db():
        s = TestSession()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        client = TestClient(app)

        # 1. 创建套件并查询列表
        create_resp = client.post(
            f"/api/projects/{pid}/suites",
            json={
                "name": "核心交易流",
                "description": "登录并查订单",
                "variables": {"tenant": "t1"},
                "cases": [
                    {"case_id": cid_order, "order_index": 10},
                    {"case_id": cid_login, "order_index": 20},
                ],
            },
        )
        assert create_resp.status_code == 201
        suite = create_resp.json()
        assert suite["case_count"] == 2
        suite_id = suite["id"]

        # 2. 对该套件做变量血缘分析，应发现乱序
        lineage_resp = client.get(
            f"/api/projects/{pid}/cases/lineage",
            params={"env_id": env_id, "suite_id": suite_id},
        )
        assert lineage_resp.status_code == 200
        lineage = lineage_resp.json()
        assert lineage["needs_reorder"] is True
        assert lineage["issue_count"] == 2

        # 3. 一键应用拓扑排序到套件
        apply_resp = client.post(
            f"/api/projects/{pid}/cases/apply-topological-order",
            json={"env_id": env_id, "suite_id": suite_id},
        )
        assert apply_resp.status_code == 200
        assert apply_resp.json()["updated_count"] == 2

        # 4. 再次检查套件血缘，断链/乱序归零
        recheck = client.get(
            f"/api/projects/{pid}/cases/lineage",
            params={"env_id": env_id, "suite_id": suite_id},
        ).json()
        assert recheck["needs_reorder"] is False
        assert recheck["issue_count"] == 0

        # 5. 删除套件不影响原始用例
        del_resp = client.delete(f"/api/suites/{suite_id}")
        assert del_resp.status_code == 204
        cases_after = client.get(f"/api/projects/{pid}/cases").json()
        assert len(cases_after) == 2
    finally:
        app.dependency_overrides.pop(get_db, None)
        mem_engine.dispose()
