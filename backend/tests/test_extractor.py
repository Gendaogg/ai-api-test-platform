import logging

import pytest

from app.engine.extractor import extract_variables


def test_extract_from_body_jsonpath() -> None:
    """支持 JSONPath 嵌套对象、数组下标，并保留 0 / False / None 等假值。"""
    response_data = {
        "status_code": 200,
        "headers": {},
        "body": {
            "code": 0,
            "data": {
                "access_token": "tok_abc123",
                "is_admin": False,
                "note": None,
                "items": [{"id": 101}, {"id": 202}],
            },
        },
    }
    rules = [
        {"var_name": "token", "source": "body", "expression": "$.data.access_token"},
        {"var_name": "first_item_id", "source": "body", "expression": "$.data.items[0].id"},
        {"var_name": "biz_code", "source": "body", "expression": "$.code"},
        {"var_name": "is_admin", "source": "body", "expression": "$.data.is_admin"},
        {"var_name": "note", "source": "body", "expression": "$.data.note"},
    ]

    result = extract_variables(response_data, rules)

    assert result["token"] == "tok_abc123"
    assert result["first_item_id"] == 101
    assert result["biz_code"] == 0 and type(result["biz_code"]) is int
    assert result["is_admin"] is False
    assert "note" in result and result["note"] is None


def test_extract_from_body_missing_path(caplog: pytest.LogCaptureFixture) -> None:
    """路径不存在时记 warning 且不中断同一批其他规则的提取。"""
    response_data = {
        "status_code": 200,
        "headers": {},
        "body": {"data": {"uid": 7}},
    }
    rules = [
        {"var_name": "missing", "source": "body", "expression": "$.data.not_exist"},
        {"var_name": "uid", "source": "body", "expression": "$.data.uid"},
    ]

    with caplog.at_level(logging.WARNING):
        result = extract_variables(response_data, rules)

    assert result == {"uid": 7}
    assert "matched nothing" in caplog.text


def test_extract_from_header_case_insensitive() -> None:
    """响应头提取不区分大小写，缺失头安全跳过。"""
    response_data = {
        "status_code": 200,
        "headers": {"x-trace-id": "trace-999", "Set-Cookie": "sid=xyz"},
        "body": {},
    }
    rules = [
        {"var_name": "trace_id", "source": "header", "expression": "X-Trace-Id"},
        {"var_name": "cookie", "source": "header", "expression": "set-cookie"},
        {"var_name": "absent", "source": "header", "expression": "X-Not-Exist"},
    ]

    result = extract_variables(response_data, rules)

    assert result == {"trace_id": "trace-999", "cookie": "sid=xyz"}


def test_extract_status_code() -> None:
    """支持提取 HTTP 状态码；状态码为 None 时安全跳过。"""
    rules = [{"var_name": "http_status", "source": "status_code"}]

    assert extract_variables({"status_code": 201}, rules) == {"http_status": 201}
    assert extract_variables({"status_code": None}, rules) == {}


def test_extract_non_json_body_and_invalid_jsonpath(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """非 JSON 响应体（HTML/None）和非法 JSONPath 表达式都不崩溃。"""
    html_response = {
        "status_code": 502,
        "headers": {"Content-Type": "text/html"},
        "body": "<html>502 Bad Gateway</html>",
    }
    rules = [
        {"var_name": "token", "source": "body", "expression": "$.data.token"},
        {"var_name": "status", "source": "status_code"},
    ]
    with caplog.at_level(logging.WARNING):
        assert extract_variables(html_response, rules) == {"status": 502}

    json_response = {"status_code": 200, "headers": {}, "body": {"a": 1}}
    bad_expr_rules = [
        {"var_name": "bad", "source": "body", "expression": "$.["},
        {"var_name": "ok", "source": "body", "expression": "$.a"},
    ]
    with caplog.at_level(logging.WARNING):
        assert extract_variables(json_response, bad_expr_rules) == {"ok": 1}
        assert "Invalid JSONPath" in caplog.text


def test_extract_empty_and_unsupported_rules() -> None:
    """空规则、缺字段、未知 source 均安全跳过。"""
    response_data = {"status_code": 200, "headers": {}, "body": {"a": 1}}
    assert extract_variables(response_data, []) == {}

    weird_rules = [
        {"source": "body", "expression": "$.a"},  # 缺 var_name
        {"var_name": "x", "source": "unknown_src", "expression": "sid"},  # 未知 source
        {"var_name": "a", "source": "body", "expression": "$.a"},  # 正常规则
    ]
    assert extract_variables(response_data, weird_rules) == {"a": 1}


def test_extract_from_cookie_with_secure_attribute() -> None:
    """支持从带 Secure/HttpOnly 的 Set-Cookie 响应头中提取纯净 Cookie 值。"""
    response_data = {
        "status_code": 200,
        "headers": {
            "Set-Cookie": "SESSION_ID=7F54B390389DA70E; Path=/; Secure; HttpOnly; SameSite=Lax"
        },
        "body": {"id": "u-1"},
    }
    rules = [
        {"var_name": "session_id", "source": "cookie", "expression": "SESSION_ID"},
        {"var_name": "missing_ck", "source": "cookie", "expression": "NOT_EXIST"},
    ]

    result = extract_variables(response_data, rules)
    assert result == {"session_id": "7F54B390389DA70E"}
