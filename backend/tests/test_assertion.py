from app.engine.assertion import all_assertions_passed, evaluate_assertions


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
