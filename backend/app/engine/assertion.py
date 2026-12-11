from typing import Any

from jsonpath_ng import parse


def _is_number(value: Any) -> bool:
    """判断是否为纯数值（排除 bool，因为 Python 中 bool 是 int 的子类）。"""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _strict_equal(actual: Any, expected: Any) -> bool:
    """严格相等比较：避免 Python 中 True == 1 / False == 0 造成误判。"""
    if isinstance(actual, bool) != isinstance(expected, bool):
        return False
    return bool(actual == expected)


def _extract_actual(
    response_data: dict[str, Any],
    rule_type: str,
    expression: str,
) -> tuple[bool, Any, str | None]:
    """根据断言类型从 response_data 提取实际值。

    返回: (found, actual_value, error_message)
    """
    if rule_type == "status_code":
        actual = response_data.get("status_code")
        if actual is None:
            return False, None, "Response status_code is missing"
        return True, actual, None

    if rule_type == "response_time":
        actual = response_data.get("response_time_ms")
        if actual is None:
            return False, None, "Response response_time_ms is missing"
        return True, actual, None

    if rule_type == "jsonpath":
        if not expression:
            return False, None, "JSONPath expression is empty"

        body = response_data.get("body")
        if not isinstance(body, (dict, list)):
            return (
                False,
                None,
                f"Response body is not JSON (got {type(body).__name__})",
            )

        try:
            matches = parse(str(expression)).find(body)
        except Exception as exc:
            return False, None, f"Invalid JSONPath '{expression}': {exc}"

        if not matches:
            return False, None, f"JSONPath '{expression}' matched nothing"

        return True, matches[0].value, None

    return False, None, f"Unsupported assertion type: '{rule_type}'"


def _compare(operator: str, actual: Any, expected: Any) -> tuple[bool, str]:
    """执行具体操作符比较，返回 (passed, message)。"""
    if operator == "eq":
        passed = _strict_equal(actual, expected)
        msg = "Passed" if passed else f"Expected {expected!r}, got {actual!r}"
        return passed, msg

    if operator == "neq":
        passed = not _strict_equal(actual, expected)
        msg = "Passed" if passed else f"Expected value != {expected!r}, got {actual!r}"
        return passed, msg

    if operator == "contains":
        if isinstance(actual, str):
            passed = str(expected) in actual
        elif isinstance(actual, (list, tuple, set, dict)):
            passed = expected in actual
        else:
            return (
                False,
                f"Cannot check 'contains' on type {type(actual).__name__} ({actual!r})",
            )
        msg = "Passed" if passed else f"Expected {actual!r} to contain {expected!r}"
        return passed, msg

    if operator == "lt":
        if not (_is_number(actual) and _is_number(expected)):
            return (
                False,
                f"Operator 'lt' requires numbers, got actual={actual!r}, expected={expected!r}",
            )
        passed = actual < expected
        msg = "Passed" if passed else f"Expected {actual!r} < {expected!r}"
        return passed, msg

    if operator == "gt":
        if not (_is_number(actual) and _is_number(expected)):
            return (
                False,
                f"Operator 'gt' requires numbers, got actual={actual!r}, expected={expected!r}",
            )
        passed = actual > expected
        msg = "Passed" if passed else f"Expected {actual!r} > {expected!r}"
        return passed, msg

    return False, f"Unsupported operator: '{operator}'"


def evaluate_assertions(
    response_data: dict[str, Any],
    rules: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """遍历执行全部断言规则，返回统一明细结果列表（遇到单条失败不中断）。"""
    results: list[dict[str, Any]] = []
    if not rules:
        return results

    for rule in rules:
        if not isinstance(rule, dict):
            results.append(
                {
                    "rule": rule,
                    "actual": None,
                    "passed": False,
                    "message": "Invalid assertion rule (not a dict)",
                }
            )
            continue

        rule_type = str(rule.get("type", "")).lower()
        operator = str(rule.get("operator", "")).lower()
        expression = str(rule.get("expression", ""))
        expected = rule.get("expected")

        found, actual, extract_err = _extract_actual(response_data, rule_type, expression)

        # exists 单独处理：仅关心字段/路径是否存在（即使字段值为 null 也算存在）
        if operator == "exists":
            # 若是未知断言类型、非法 JSONPath 或非 JSON 响应体等硬错误，直接判失败
            if extract_err and (
                extract_err.startswith("Unsupported assertion type")
                or extract_err.startswith("Invalid JSONPath")
                or extract_err.startswith("JSONPath expression is empty")
                or extract_err.startswith("Response body is not JSON")
            ):
                results.append(
                    {
                        "rule": rule,
                        "actual": None,
                        "passed": False,
                        "message": extract_err,
                    }
                )
                continue

            if expected is None or (isinstance(expected, str) and expected.strip() == ""):
                expected_exists = True
            elif isinstance(expected, str):
                expected_exists = expected.strip().lower() not in {"false", "0", "no"}
            else:
                expected_exists = bool(expected)
            passed = found == expected_exists
            if passed:
                msg = "Passed"
            elif expected_exists:
                msg = extract_err or "Expected target to exist, but it does not"
            else:
                msg = f"Expected target not to exist, but found {actual!r}"

            results.append(
                {
                    "rule": rule,
                    "actual": actual,
                    "passed": passed,
                    "message": msg,
                }
            )
            continue

        # 非 exists 操作符：如果目标值根本没取到，直接判定失败
        if not found:
            results.append(
                {
                    "rule": rule,
                    "actual": None,
                    "passed": False,
                    "message": extract_err or "Failed to extract actual value",
                }
            )
            continue

        passed, msg = _compare(operator, actual, expected)
        results.append(
            {
                "rule": rule,
                "actual": actual,
                "passed": passed,
                "message": msg,
            }
        )

    return results


def all_assertions_passed(results: list[dict[str, Any]]) -> bool:
    """仅当全部断言结果均为 passed=True 时返回 True。"""
    return all(bool(item.get("passed")) for item in results)
