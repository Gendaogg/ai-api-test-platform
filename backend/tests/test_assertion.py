import pytest
from pydantic import ValidationError

from app.engine.assertion import all_assertions_passed, evaluate_assertions
from app.schemas.test_case import AssertionRule


def _sample_response() -> dict:
    return {
        "status_code": 200,
        "headers": {"Content-Type": "application/json"},
        "response_time_ms": 180,
        "body": {
            "code": 0,
            "message": "login success",
            "data": {
                "token": "tok_123",
                "is_vip": True,
                "note": None,
                "roles": ["user", "qa"],
                "score": 85,
            },
        },
    }


def test_status_code_and_response_time_pass_and_fail() -> None:
    """覆盖 status_code 与 response_time 的 eq / neq / lt / gt 正反向分支。"""
    resp = _sample_response()
    rules = [
        {"type": "status_code", "operator": "eq", "expected": 200},
        {"type": "status_code", "operator": "neq", "expected": 500},
        {"type": "response_time", "operator": "lt", "expected": 500},
        {"type": "response_time", "operator": "gt", "expected": 100},
        # 下面两条故意失败，验证不会在第一条失败时提前中断
        {"type": "status_code", "operator": "eq", "expected": 201},
        {"type": "response_time", "operator": "lt", "expected": 50},
    ]

    results = evaluate_assertions(resp, rules)

    assert len(results) == 6
    assert [r["passed"] for r in results] == [True, True, True, True, False, False]
    assert results[4]["actual"] == 200
    assert results[5]["actual"] == 180
    assert all_assertions_passed(results) is False


def test_jsonpath_eq_neq_and_bool_int_strictness() -> None:
    """覆盖 jsonpath 的 eq/neq，以及 True!=1、False!=0 的严格类型校验。"""
    resp = _sample_response()
    rules = [
        {"type": "jsonpath", "expression": "$.code", "operator": "eq", "expected": 0},
        {"type": "jsonpath", "expression": "$.code", "operator": "neq", "expected": 1},
        {"type": "jsonpath", "expression": "$.data.is_vip", "operator": "eq", "expected": True},
        # 严格类型：bool True 不能误判为等于 int 1；int 0 不能误判为等于 bool False
        {"type": "jsonpath", "expression": "$.data.is_vip", "operator": "eq", "expected": 1},
        {"type": "jsonpath", "expression": "$.code", "operator": "eq", "expected": False},
    ]

    results = evaluate_assertions(resp, rules)

    assert [r["passed"] for r in results] == [True, True, True, False, False]


def test_contains_operator_for_string_list_dict_and_non_iterable() -> None:
    """覆盖 contains 对字符串、列表、字典以及不可迭代类型（int）的正反向行为。"""
    resp = _sample_response()
    rules = [
        {"type": "jsonpath", "expression": "$.message", "operator": "contains", "expected": "success"},
        {"type": "jsonpath", "expression": "$.data.roles", "operator": "contains", "expected": "qa"},
        {"type": "jsonpath", "expression": "$.data", "operator": "contains", "expected": "token"},
        {"type": "jsonpath", "expression": "$.message", "operator": "contains", "expected": "failed"},
        {"type": "jsonpath", "expression": "$.data.score", "operator": "contains", "expected": 8},
    ]

    results = evaluate_assertions(resp, rules)

    assert [r["passed"] for r in results] == [True, True, True, False, False]


def test_exists_operator_including_null_and_missing_fields() -> None:
    """覆盖 exists：值为 null 的字段依然算存在；缺失路径算不存在；支持 expected=False。"""
    resp = _sample_response()
    rules = [
        {"type": "jsonpath", "expression": "$.data.token", "operator": "exists"},
        {"type": "jsonpath", "expression": "$.data.token", "operator": "exists", "expected": ""},
        {"type": "jsonpath", "expression": "$.data.note", "operator": "exists"},
        {"type": "jsonpath", "expression": "$.data.not_here", "operator": "exists"},
        {"type": "jsonpath", "expression": "$.data.not_here", "operator": "exists", "expected": False},
        {"type": "jsonpath", "expression": "$.data.not_here", "operator": "exists", "expected": "false"},
        {"type": "jsonpath", "expression": "$.data.token", "operator": "exists", "expected": False},
    ]

    results = evaluate_assertions(resp, rules)

    assert [r["passed"] for r in results] == [True, True, True, False, True, True, False]


def test_gt_lt_with_numbers_and_invalid_types() -> None:
    """覆盖 lt / gt 的数值比较，以及对字符串/布尔值等非法比较类型的安全兜底。"""
    resp = _sample_response()
    rules = [
        {"type": "jsonpath", "expression": "$.data.score", "operator": "gt", "expected": 80},
        {"type": "jsonpath", "expression": "$.data.score", "operator": "lt", "expected": 80},
        {"type": "jsonpath", "expression": "$.message", "operator": "gt", "expected": 10},
        {"type": "jsonpath", "expression": "$.data.is_vip", "operator": "gt", "expected": 0},
    ]

    results = evaluate_assertions(resp, rules)

    assert [r["passed"] for r in results] == [True, False, False, False]


def test_non_json_body_missing_path_and_invalid_rules() -> None:
    """覆盖非 JSON 响应体、路径缺失、非法 JSONPath、未知 type/operator 均安全判失败。"""
    html_resp = {
        "status_code": 502,
        "response_time_ms": 40,
        "body": "<html>502 Bad Gateway</html>",
    }
    rules = [
        {"type": "jsonpath", "expression": "$.code", "operator": "eq", "expected": 0},
        {"type": "jsonpath", "expression": "$.code", "operator": "neq", "expected": 1},
        {"type": "jsonpath", "expression": "$.[", "operator": "exists"},
        {"type": "unknown_type", "operator": "eq", "expected": 1},
        {"type": "status_code", "operator": "unknown_op", "expected": 502},
        {"type": "status_code", "operator": "eq", "expected": 502},
    ]

    results = evaluate_assertions(html_resp, rules)

    assert [r["passed"] for r in results] == [False, False, False, False, False, True]
    assert "not JSON" in results[0]["message"]


def test_all_assertions_passed_helper() -> None:
    """全部通过或无规则时返回 True。"""
    resp = _sample_response()
    passed_results = evaluate_assertions(
        resp,
        [
            {"type": "status_code", "operator": "eq", "expected": 200},
            {"type": "jsonpath", "expression": "$.code", "operator": "eq", "expected": 0},
        ],
    )
    assert all_assertions_passed(passed_results) is True
    assert all_assertions_passed(evaluate_assertions(resp, [])) is True


def test_header_and_cookie_assertions() -> None:
    """覆盖 header（大小写不敏感 + 多条 Set-Cookie 合并）与 cookie 断言。"""
    resp = {
        "status_code": 200,
        "headers": {
            "Content-Type": "application/json; charset=utf-8",
            "X-Trace-Id": "trace-9527",
        },
        "set_cookie_headers": [
            "SESSION_ID=sess_abc123; Path=/; HttpOnly; Secure",
            "theme=dark; Path=/",
        ],
        "cookies": {"theme": "dark"},
        "response_time_ms": 60,
        "body": {"ok": True},
    }
    rules = [
        {"type": "header", "expression": "content-type", "operator": "contains", "expected": "application/json"},
        {"type": "header", "expression": "X-Trace-Id", "operator": "regex", "expected": r"^trace-\d+$"},
        {"type": "header", "expression": "Set-Cookie", "operator": "contains", "expected": "HttpOnly"},
        {"type": "header", "expression": "X-Missing", "operator": "exists", "expected": False},
        {"type": "header", "expression": "", "operator": "exists", "expected": False},
        {"type": "cookie", "expression": "SESSION_ID", "operator": "eq", "expected": "sess_abc123"},
        {"type": "cookie", "expression": "SESSION_ID", "operator": "exists", "expected": True},
        {"type": "cookie", "expression": "NO_SUCH_COOKIE", "operator": "exists", "expected": False},
        {"type": "cookie", "expression": "NO_SUCH_COOKIE", "operator": "eq", "expected": "x"},
    ]

    results = evaluate_assertions(resp, rules)

    assert [r["passed"] for r in results] == [True, True, True, True, False, True, True, True, False]
    assert "Header name expression is empty" in results[4]["message"]


def test_in_regex_and_length_operators() -> None:
    """覆盖 in（严格 bool 隔离）、regex（含非法正则兜底）与 length_eq/gt/lt。"""
    resp = _sample_response()
    rules = [
        # in 操作符正向与严格类型反向
        {"type": "status_code", "operator": "in", "expected": [200, 201]},
        {"type": "jsonpath", "expression": "$.data.roles[0]", "operator": "in", "expected": ["user", "admin"]},
        {"type": "jsonpath", "expression": "$.data.is_vip", "operator": "in", "expected": [1, 2]},
        {"type": "jsonpath", "expression": "$.code", "operator": "in", "expected": [False, True]},
        {"type": "jsonpath", "expression": "$.message", "operator": "in", "expected": "login success"},
        # regex 操作符正向、反向、非字符串、坏正则
        {"type": "jsonpath", "expression": "$.data.token", "operator": "regex", "expected": r"^tok_\d{3}$"},
        {"type": "jsonpath", "expression": "$.data.token", "operator": "regex", "expected": r"^jwt_"},
        {"type": "jsonpath", "expression": "$.data.score", "operator": "regex", "expected": r"\d+"},
        {"type": "jsonpath", "expression": "$.message", "operator": "regex", "expected": "[unclosed"},
        # length_* 对 list / str / dict 与非法类型兜底
        {"type": "jsonpath", "expression": "$.data.roles", "operator": "length_eq", "expected": 2},
        {"type": "jsonpath", "expression": "$.data.token", "operator": "length_gt", "expected": 3},
        {"type": "jsonpath", "expression": "$.data", "operator": "length_lt", "expected": 10},
        {"type": "jsonpath", "expression": "$.data.roles", "operator": "length_gt", "expected": 5},
        {"type": "jsonpath", "expression": "$.data.score", "operator": "length_eq", "expected": 2},
        {"type": "jsonpath", "expression": "$.data.roles", "operator": "length_eq", "expected": True},
    ]

    results = evaluate_assertions(resp, rules)

    assert [r["passed"] for r in results] == [
        True, True, False, False, False,
        True, False, False, False,
        True, True, True, False, False, False,
    ]
    assert "Invalid regex pattern" in results[8]["message"]


def test_json_schema_assertion_full_body_subtree_and_errors() -> None:
    """覆盖 json_schema 整包/子树契约校验、严格类型校验及非法 Schema 兜底。"""
    resp = _sample_response()
    full_schema = {
        "type": "object",
        "required": ["code", "message", "data"],
        "properties": {
            "code": {"type": "integer"},
            "message": {"type": "string", "minLength": 1},
            "data": {
                "type": "object",
                "required": ["token", "roles", "score"],
                "properties": {
                    "token": {"type": "string"},
                    "is_vip": {"type": "boolean"},
                    "roles": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "score": {"type": "integer", "minimum": 0, "maximum": 100},
                },
            },
        },
    }
    wrong_type_schema = {
        "type": "object",
        "required": ["is_vip", "score"],
        "properties": {
            "is_vip": {"type": "integer"},  # bool 不能通过 integer 校验
            "score": {"type": "string"},
        },
    }
    rules = [
        {"type": "json_schema", "expression": None, "operator": "schema", "expected": full_schema},
        {"type": "json_schema", "expression": "$", "operator": "eq", "expected": full_schema},
        {
            "type": "jsonpath",
            "expression": "$.data",
            "operator": "schema",
            "expected": {"type": "object", "required": ["token"], "properties": {"token": {"type": "string"}}},
        },
        {"type": "json_schema", "expression": "$.data", "operator": "schema", "expected": wrong_type_schema},
        {"type": "json_schema", "operator": "schema", "expected": {"type": "not_a_valid_type"}},
        {"type": "json_schema", "operator": "schema", "expected": ["not", "an", "object"]},
    ]

    results = evaluate_assertions(resp, rules)

    assert [r["passed"] for r in results] == [True, True, True, False, False, False]
    assert "Schema validation failed (2 error(s))" in results[3]["message"]
    assert "$.is_vip" in results[3]["message"]
    assert "Invalid JSON Schema definition" in results[4]["message"]


def test_assertion_rule_pydantic_schema_validation() -> None:
    """验证 Pydantic AssertionRule 对新维度、新操作符与 {{var}} 占位符的强校验。"""
    valid_rules = [
        {"type": "status_code", "operator": "in", "expected": [200, 201]},
        {"type": "header", "expression": "Content-Type", "operator": "contains", "expected": "json"},
        {"type": "cookie", "expression": "SESSION_ID", "operator": "exists", "expected": True},
        {"type": "json_schema", "operator": "schema", "expected": {"type": "object"}},
        {"type": "jsonpath", "expression": "$.items", "operator": "length_gt", "expected": "{{min_len}}"},
    ]
    for raw in valid_rules:
        assert AssertionRule.model_validate(raw)

    invalid_rules = [
        {"type": "header", "operator": "exists", "expected": True},
        {"type": "cookie", "expression": "   ", "operator": "exists", "expected": True},
        {"type": "json_schema", "operator": "schema", "expected": "not_a_dict"},
        {"type": "status_code", "operator": "in", "expected": []},
        {"type": "jsonpath", "expression": "$.items", "operator": "length_eq", "expected": -1},
        {"type": "jsonpath", "expression": "$.items", "operator": "length_eq", "expected": True},
    ]
    for raw in invalid_rules:
        with pytest.raises(ValidationError):
            AssertionRule.model_validate(raw)
