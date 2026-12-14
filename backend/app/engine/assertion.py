import json
import re
from typing import Any

from jsonpath_ng import parse
from jsonschema import SchemaError
from jsonschema.validators import validator_for

from app.engine.extractor import parse_cookies_from_headers

MAX_REGEX_PATTERN_LEN = 500
MAX_SCHEMA_ERROR_DETAILS = 5

HARD_EXTRACT_ERROR_PREFIXES = (
    "Unsupported assertion type",
    "Invalid JSONPath",
    "JSONPath expression is empty",
    "Header name expression is empty",
    "Cookie name expression is empty",
    "Response body is not JSON",
)


def _is_number(value: Any) -> bool:
    """判断是否为纯数值（排除 bool，因为 Python 中 bool 是 int 的子类）。"""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_non_negative_int(value: Any) -> bool:
    """判断是否为非负纯整数（排除 bool）。"""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _strict_equal(actual: Any, expected: Any) -> bool:
    """严格相等比较：避免 Python 中 True == 1 / False == 0 造成误判。"""
    if isinstance(actual, bool) != isinstance(expected, bool):
        return False
    return bool(actual == expected)


def _validate_json_schema(actual: Any, expected: Any) -> tuple[bool, str]:
    """使用标准 jsonschema 校验响应体/子树是否满足 JSON Schema 契约。"""
    schema: Any = expected
    if isinstance(expected, str):
        try:
            schema = json.loads(expected)
        except json.JSONDecodeError as exc:
            return False, f"Invalid JSON Schema string: {exc}"

    if not isinstance(schema, dict):
        return False, f"JSON Schema must be a JSON object, got {type(schema).__name__}"

    validator_cls = validator_for(schema)
    try:
        validator_cls.check_schema(schema)
    except SchemaError as exc:
        return False, f"Invalid JSON Schema definition: {exc.message}"

    validator = validator_cls(schema)
    errors = sorted(validator.iter_errors(actual), key=lambda err: list(err.absolute_path))
    if not errors:
        return True, "Passed"

    details: list[str] = []
    for err in errors[:MAX_SCHEMA_ERROR_DETAILS]:
        if err.absolute_path:
            path = "$." + ".".join(str(part) for part in err.absolute_path)
        else:
            path = "$"
        details.append(f"{path}: {err.message}")

    suffix = f" (+{len(errors) - MAX_SCHEMA_ERROR_DETAILS} more)" if len(errors) > MAX_SCHEMA_ERROR_DETAILS else ""
    return False, f"Schema validation failed ({len(errors)} error(s)): {'; '.join(details)}{suffix}"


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

    if rule_type == "header":
        header_name = expression.strip()
        if not header_name:
            return False, None, "Header name expression is empty"

        key = header_name.lower()
        # 多个 Set-Cookie 响应头时合并保留，避免 dict 覆盖丢失 HttpOnly/Secure 属性
        if key == "set-cookie":
            set_cookie_list = response_data.get("set_cookie_headers")
            if isinstance(set_cookie_list, list) and set_cookie_list:
                combined = "\n".join(str(item) for item in set_cookie_list)
                return True, combined, None

        raw_headers = response_data.get("headers") or {}
        headers_lower = {str(k).lower(): v for k, v in raw_headers.items()}
        if key in headers_lower:
            return True, headers_lower[key], None
        return False, None, f"Header '{header_name}' not found"

    if rule_type == "cookie":
        cookie_name = expression.strip()
        if not cookie_name:
            return False, None, "Cookie name expression is empty"

        raw_headers = response_data.get("headers") or {}
        cookies_map = parse_cookies_from_headers(
            raw_headers, response_data.get("set_cookie_headers")
        )
        if isinstance(response_data.get("cookies"), dict):
            for ck, cv in response_data["cookies"].items():
                cookies_map[str(ck)] = str(cv)

        if cookie_name in cookies_map:
            return True, cookies_map[cookie_name], None
        return False, None, f"Cookie '{cookie_name}' not found"

    if rule_type in ("jsonpath", "json_schema"):
        body = response_data.get("body")
        if not isinstance(body, (dict, list)):
            return (
                False,
                None,
                f"Response body is not JSON (got {type(body).__name__})",
            )

        expr = expression.strip()
        # json_schema 允许留空或写 $，表示校验整个 JSON 响应体
        if rule_type == "json_schema" and (not expr or expr == "$"):
            return True, body, None

        if not expr:
            return False, None, "JSONPath expression is empty"

        try:
            matches = parse(expr).find(body)
        except Exception as exc:
            return False, None, f"Invalid JSONPath '{expr}': {exc}"

        if not matches:
            return False, None, f"JSONPath '{expr}' matched nothing"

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

    if operator == "in":
        if not isinstance(expected, (list, tuple, set)):
            return (
                False,
                f"Operator 'in' requires a list of expected values, got {type(expected).__name__}",
            )
        # 严格类型匹配，避免 Python 中 True in [1, 2] 误判为 True
        passed = any(_strict_equal(actual, item) for item in expected)
        msg = "Passed" if passed else f"Expected {actual!r} to be in {expected!r}"
        return passed, msg

    if operator == "regex":
        if not isinstance(actual, str):
            return (
                False,
                f"Operator 'regex' requires a string actual value, got {type(actual).__name__} ({actual!r})",
            )
        if not isinstance(expected, str) or not expected:
            return False, f"Operator 'regex' requires a non-empty pattern string, got {expected!r}"
        if len(expected) > MAX_REGEX_PATTERN_LEN:
            return False, f"Regex pattern exceeds max length ({MAX_REGEX_PATTERN_LEN})"
        try:
            pattern = re.compile(expected)
        except re.error as exc:
            return False, f"Invalid regex pattern '{expected}': {exc}"
        passed = pattern.search(actual) is not None
        msg = "Passed" if passed else f"Expected {actual!r} to match regex {expected!r}"
        return passed, msg

    if operator in ("length_eq", "length_gt", "length_lt"):
        if not isinstance(actual, (str, list, dict, tuple, set)):
            return (
                False,
                f"Operator '{operator}' requires a sized value (str/list/dict), got {type(actual).__name__}",
            )
        if not _is_non_negative_int(expected):
            return (
                False,
                f"Operator '{operator}' requires a non-negative integer expected value, got {expected!r}",
            )
        actual_len = len(actual)
        if operator == "length_eq":
            passed = actual_len == expected
            msg = "Passed" if passed else f"Expected length == {expected}, got {actual_len}"
        elif operator == "length_gt":
            passed = actual_len > expected
            msg = "Passed" if passed else f"Expected length > {expected}, got {actual_len}"
        else:
            passed = actual_len < expected
            msg = "Passed" if passed else f"Expected length < {expected}, got {actual_len}"
        return passed, msg

    if operator == "schema":
        return _validate_json_schema(actual, expected)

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
        expression = "" if rule.get("expression") is None else str(rule.get("expression"))
        expected = rule.get("expected")

        found, actual, extract_err = _extract_actual(response_data, rule_type, expression)

        # exists 单独处理：仅关心字段/路径/Header/Cookie 是否存在（即使值为 null 也算存在）
        if operator == "exists":
            if extract_err and extract_err.startswith(HARD_EXTRACT_ERROR_PREFIXES):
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

        # json_schema 类型默认走契约校验（兼容 operator 传 "schema" 或 "eq"）
        effective_operator = "schema" if rule_type == "json_schema" and operator in ("", "eq", "schema") else operator
        passed, msg = _compare(effective_operator, actual, expected)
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
