import logging
from typing import Any

from jsonpath_ng import parse

logger = logging.getLogger(__name__)


def extract_variables(
    response_data: dict[str, Any],
    rules: list[dict[str, Any]],
) -> dict[str, Any]:
    """按规则从响应体(body)、响应头(header)或状态码(status_code)提取变量。

    单条规则提取失败时仅记录 warning 日志，不抛异常中断后续提取。
    """
    extracted: dict[str, Any] = {}
    if not rules:
        return extracted

    # 预先把响应头的键统一转成小写，实现大小写不敏感匹配
    raw_headers = response_data.get("headers") or {}
    headers_lower = {str(k).lower(): v for k, v in raw_headers.items()}

    for rule in rules:
        if not isinstance(rule, dict):
            logger.warning("Invalid extractor rule (not a dict): %s", rule)
            continue

        var_name = rule.get("var_name")
        source = str(rule.get("source", "")).lower()
        expression = rule.get("expression", "")

        if not var_name or not source:
            logger.warning("Incomplete extractor rule skipped: %s", rule)
            continue

        if source == "status_code":
            status_code = response_data.get("status_code")
            if status_code is not None:
                extracted[var_name] = status_code
            else:
                logger.warning("Failed to extract status_code for var '%s': missing", var_name)

        elif source == "header":
            if not expression:
                logger.warning("Empty header expression for var '%s'", var_name)
                continue
            key = str(expression).lower()
            if key in headers_lower:
                extracted[var_name] = headers_lower[key]
            else:
                logger.warning(
                    "Header '%s' not found when extracting var '%s'", expression, var_name
                )

        elif source == "body":
            if not expression:
                logger.warning("Empty JSONPath expression for var '%s'", var_name)
                continue
            body = response_data.get("body")
            if not isinstance(body, (dict, list)):
                logger.warning(
                    "Response body is not JSON (got %s), skip extracting var '%s'",
                    type(body).__name__,
                    var_name,
                )
                continue
            try:
                jsonpath_expr = parse(str(expression))
                matches = jsonpath_expr.find(body)
            except Exception as exc:
                logger.warning(
                    "Invalid JSONPath '%s' for var '%s': %s", expression, var_name, exc
                )
                continue

            if matches:
                extracted[var_name] = matches[0].value
            else:
                logger.warning(
                    "JSONPath '%s' matched nothing for var '%s'", expression, var_name
                )

        else:
            logger.warning(
                "Unsupported extractor source '%s' for var '%s'", source, var_name
            )

    return extracted
