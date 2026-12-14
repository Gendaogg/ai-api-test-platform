import json

import httpx

from app.engine.context import RuntimeContext
from app.engine.executor import (
    MAX_RESPONSE_BODY_BYTES,
    TRUNCATED_SUFFIX,
    CaseExecutor,
    CaseSpec,
)


def test_chained_login_and_authenticated_order_query() -> None:
    """用 MockTransport 验证：登录提取 Token/uid/trace_id -> 下游携带鉴权通过。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/login":
            payload = json.loads(request.content.decode("utf-8"))
            assert payload == {"username": "tester01", "password": "secret"}
            return httpx.Response(
                status_code=200,
                headers={"X-Trace-Id": "trace-2026"},
                json={
                    "code": 0,
                    "data": {"access_token": "jwt_tok_888", "user_id": 42},
                },
            )

        if request.method == "GET" and request.url.path == "/api/orders/42":
            if request.headers.get("Authorization") != "Bearer jwt_tok_888":
                return httpx.Response(status_code=401, json={"code": 401, "msg": "unauthorized"})
            assert request.headers.get("X-Trace-Id") == "trace-2026"
            return httpx.Response(
                status_code=200,
                json={"code": 0, "data": {"order_id": 1001, "owner_id": 42}},
            )

        return httpx.Response(status_code=404, json={"code": 404, "msg": "not found"})

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    ctx = RuntimeContext({"username": "tester01", "password": "secret"})
    executor = CaseExecutor(
        base_url="https://mock.local/",
        context=ctx,
        client=mock_client,
    )

    cases = [
        CaseSpec(
            case_id=1,
            case_name="用户登录获取 Token",
            method="POST",
            path="/api/login",
            body={"username": "{{username}}", "password": "{{password}}"},
            extractors=[
                {"var_name": "token", "source": "body", "expression": "$.data.access_token"},
                {"var_name": "uid", "source": "body", "expression": "$.data.user_id"},
                {"var_name": "trace_id", "source": "header", "expression": "x-trace-id"},
            ],
            assertions=[
                {"type": "status_code", "operator": "eq", "expected": 200},
                {"type": "jsonpath", "expression": "$.code", "operator": "eq", "expected": 0},
            ],
        ),
        CaseSpec(
            case_id=2,
            case_name="携带 Token 查询用户订单",
            method="GET",
            path="/api/orders/{{uid}}",
            headers={
                "Authorization": "Bearer {{token}}",
                "X-Trace-Id": "{{trace_id}}",
            },
            assertions=[
                {"type": "status_code", "operator": "eq", "expected": 200},
                {"type": "jsonpath", "expression": "$.data.owner_id", "operator": "eq", "expected": 42},
                {"type": "response_time", "operator": "lt", "expected": 2000},
            ],
        ),
    ]

    with mock_client:
        results = executor.run_suite(cases)

    assert len(results) == 2
    assert results[0].status == "passed"
    # RuntimeContext 保留明文供下游鉴权使用，而落库快照/extracted_vars 默认自动脱敏
    assert ctx.get("token") == "jwt_tok_888"
    assert results[0].extracted_vars == {
        "token": "***",
        "uid": 42,
        "trace_id": "trace-2026",
    }
    assert results[0].request_snapshot["body"] == {"username": "tester01", "password": "***"}
    assert results[1].status == "passed"
    # 验证请求快照保存渲染后的真实 URL，且 Authorization 保留 Bearer 方案名并对凭据打码
    assert results[1].request_snapshot["url"] == "https://mock.local/api/orders/42"
    assert results[1].request_snapshot["headers"]["Authorization"] == "Bearer ***"
    assert results[1].request_snapshot["headers"]["X-Trace-Id"] == "trace-2026"


def test_assertion_failure_marks_case_failed() -> None:
    """收到 500 响应时，用例标记为 failed 并记录完整断言失败明细。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=500, json={"code": 5000, "msg": "internal error"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        executor = CaseExecutor(base_url="https://mock.local", client=client)
        result = executor.run_case(
            CaseSpec(
                case_id=3,
                case_name="异常接口",
                method="GET",
                path="/api/buggy",
                assertions=[
                    {"type": "status_code", "operator": "eq", "expected": 200},
                    {"type": "jsonpath", "expression": "$.code", "operator": "eq", "expected": 0},
                ],
            )
        )

    assert result.status == "failed"
    assert result.response_status == 500
    assert [a["passed"] for a in result.assertion_results] == [False, False]
    assert result.error_message is None


def test_network_timeout_marks_error_and_continues_suite() -> None:
    """网络超时记为 error 且不进断言器，同时不影响后续用例继续执行。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/slow":
            raise httpx.ConnectTimeout("timed out connecting to host")
        return httpx.Response(status_code=200, json={"ok": True})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        executor = CaseExecutor(base_url="https://mock.local", client=client)
        results = executor.run_suite(
            [
                CaseSpec(
                    case_id=10,
                    case_name="超时接口",
                    method="GET",
                    path="/api/slow",
                    assertions=[{"type": "status_code", "operator": "eq", "expected": 200}],
                ),
                CaseSpec(
                    case_id=11,
                    case_name="正常接口",
                    method="GET",
                    path="/api/ping",
                    assertions=[{"type": "status_code", "operator": "eq", "expected": 200}],
                ),
            ]
        )

    assert results[0].status == "error"
    assert results[0].response_status is None
    assert results[0].assertion_results == []
    assert results[0].error_message is not None and "ConnectTimeout" in results[0].error_message
    assert results[1].status == "passed"


def test_large_response_body_truncated_to_10kb() -> None:
    """超过 10KB 的响应体做截断保护并追加提示后缀。"""
    huge_text = "A" * (MAX_RESPONSE_BODY_BYTES + 2048)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=200, text=huge_text)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        executor = CaseExecutor(base_url="https://mock.local", client=client)
        result = executor.run_case(
            CaseSpec(
                case_id=20,
                case_name="大响应体接口",
                method="GET",
                path="/api/huge",
                assertions=[{"type": "status_code", "operator": "eq", "expected": 200}],
            )
        )

    assert result.status == "passed"
    assert result.response_body is not None
    assert result.response_body.endswith(TRUNCATED_SUFFIX)
    assert len(result.response_body.encode("utf-8")) <= MAX_RESPONSE_BODY_BYTES + len(
        TRUNCATED_SUFFIX.encode("utf-8")
    )


def test_post_empty_body_preserved_and_get_empty_body_omitted() -> None:
    """POST 空对象 {} 正常发送（支持缺参边界测试）；GET 默认 {} 不发送请求体。"""
    seen_bodies: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(request.content)
        return httpx.Response(status_code=200, json={"ok": True})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        executor = CaseExecutor(base_url="https://mock.local", client=client)
        executor.run_suite(
            [
                CaseSpec(case_id=30, case_name="POST空体", method="POST", path="/api/create", body={}),
                CaseSpec(case_id=31, case_name="GET默认空体", method="GET", path="/api/list", body={}),
            ]
        )

    assert seen_bodies[0] == b"{}"
    assert seen_bodies[1] == b""


def test_chained_secure_cookie_extraction_over_plain_http() -> None:
    """明文 HTTP 收到带 Secure 的 Set-Cookie 时，可通过 cookie 提取器传给下游接口。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/auth/login":
            return httpx.Response(
                status_code=200,
                headers={
                    "Set-Cookie": "SESSION_ID=ABC123XYZ; Path=/; Secure; HttpOnly; SameSite=Lax"
                },
                json={"id": "u-100", "email": "1@1.com"},
            )
        if request.method == "GET" and request.url.path == "/api/user/me":
            if request.headers.get("Cookie") == "SESSION_ID=ABC123XYZ":
                return httpx.Response(status_code=200, json={"id": "u-100", "email": "1@1.com"})
            return httpx.Response(status_code=401, text="Unauthorized")
        return httpx.Response(status_code=404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        executor = CaseExecutor(base_url="http://192.168.88.225:8080", client=client)
        results = executor.run_suite(
            [
                CaseSpec(
                    case_id=40,
                    case_name="登录提取 Secure Cookie",
                    method="POST",
                    path="/api/auth/login",
                    body={"email": "1@1.com", "password": "123"},
                    extractors=[
                        {"var_name": "session_id", "source": "cookie", "expression": "SESSION_ID"}
                    ],
                    assertions=[{"type": "status_code", "operator": "eq", "expected": 200}],
                ),
                CaseSpec(
                    case_id=41,
                    case_name="携带 Cookie 查用户信息",
                    method="GET",
                    path="/api/user/me",
                    headers={"Cookie": "SESSION_ID={{session_id}}"},
                    assertions=[
                        {"type": "status_code", "operator": "eq", "expected": 200},
                        {"type": "jsonpath", "expression": "$.id", "operator": "eq", "expected": "u-100"},
                    ],
                ),
            ]
        )

    assert results[0].status == "passed"
    # 下游接口 handler 已断言收到真实 SESSION_ID=ABC123XYZ，同时落库提取变量与请求头快照被自动脱敏
    assert executor.context.get("session_id") == "ABC123XYZ"
    assert results[0].extracted_vars == {"session_id": "***"}
    assert results[1].status == "passed"
    assert results[1].request_snapshot["headers"]["Cookie"] == "SESSION_ID=***"


def test_assertion_expected_renders_context_variables() -> None:
    """断言规则中的 {{var}} 期望值也能按当前上下文自动渲染。"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=200, json={"email": "1@1.com", "id": "u-1"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        ctx = RuntimeContext({"email": "1@1.com"})
        executor = CaseExecutor(base_url="http://mock.local", context=ctx, client=client)
        result = executor.run_case(
            CaseSpec(
                case_id=42,
                case_name="动态断言期望值渲染",
                method="GET",
                path="/api/user/me",
                assertions=[
                    {"type": "status_code", "operator": "eq", "expected": 200},
                    {"type": "jsonpath", "expression": "$.email", "operator": "eq", "expected": "{{email}}"},
                ],
            )
        )

    assert result.status == "passed"
    assert result.assertion_results[1]["rule"]["expected"] == "1@1.com"


def test_executor_renders_dynamic_functions_for_idempotent_registration() -> None:
    """验证执行器渲染 {{$random_email}} 与 {{$hmac_sha256(...)}}，支持可重复注册+链式校验。"""
    seen_emails: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/users":
            payload = request.read().decode("utf-8")
            import json as _json

            body = _json.loads(payload)
            assert body["email"] not in seen_emails
            seen_emails.append(body["email"])
            assert len(request.headers.get("X-Sign", "")) == 64
            assert isinstance(body["ts"], int)
            return httpx.Response(
                status_code=201,
                json={"id": f"u-{len(seen_emails)}", "email": body["email"]},
            )
        return httpx.Response(status_code=404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        ctx = RuntimeContext({"api_secret": "s3cr3t", "app_id": "demo"})
        executor = CaseExecutor(base_url="http://mock.local", context=ctx, client=client)
        spec = CaseSpec(
            case_id=50,
            case_name="动态邮箱防 409 重复注册",
            method="POST",
            path="/api/users",
            headers={"X-Sign": "{{$hmac_sha256(api_secret, app_id)}}"},
            body={"email": "{{$random_email}}", "ts": "{{$timestamp}}"},
            extractors=[{"var_name": "created_email", "source": "body", "expression": "$.email"}],
            assertions=[
                {"type": "status_code", "operator": "eq", "expected": 201},
                {"type": "jsonpath", "expression": "$.email", "operator": "exists", "expected": True},
            ],
        )

        # 连续执行两次均通过且生成不同邮箱，验证回归幂等性
        res1 = executor.run_case(spec)
        res2 = executor.run_case(spec)

    assert res1.status == "passed"
    assert res2.status == "passed"
    assert len(seen_emails) == 2
    assert seen_emails[0] != seen_emails[1]
    assert res2.extracted_vars["created_email"] == seen_emails[1]
