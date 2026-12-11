from http.cookies import SimpleCookie
import logging
from typing import Any

from jsonpath_ng import parse

logger = logging.getLogger(__name__)


def parse_cookies_from_headers(raw_headers: dict[str, Any], set_cookie_list: list[str] | None = None) -> dict[str, str]:
    """从 Set-Cookie 响应头解析出纯净的 {cookie_name: cookie_value}，不受 Secure 属性限制。"""
    parsed: dict[str, str] = {}
    candidates: list[str] = []

    if set_cookie_list:
        candidates.extend(set_cookie_list)
    else:
        for k, v in raw_headers.items():
            if str(k).lower() == "set-cookie":
                if isinstance(v, list):
                    candidates.extend(str(item) for item in v)
                elif v is not None:
                    candidates.append(str(v))

    for header_val in candidates:
        jar = SimpleCookie()
        try:
            jar.load(header_val)
            for name, morsel in jar.items():
                parsed[name] = morsel.value
        except Exception:
            # 兜底按第一个分号前的 key=value 切分
            first_part = header_val.split(";", 1)[0].strip()
            if "=" in first_part:
                name, val = first_part.split("=", 1)
                if name.strip():
                    parsed[name.strip()] = val.strip()

    return parsed


def extract_variables(
    response_data: dict[str, Any],
    rules: list[dict[str, Any]],
) -> dict[str, Any]:
    """按规则从响应体(body)、响应头(header)、Cookie(cookie)或状态码(status_code)提取变量。

    单条规则提取失败时仅记录 warning 日志，不抛异常中断后续提取。
    """
    extracted: dict[str, Any] = {}
    if not rules:
        return extracted

    # 预先把响应头的键统一转成小写，实现大小写不敏感匹配
    raw_headers = response_data.get("headers") or {}
    headers_lower = {str(k).lower(): v for k, v in raw_headers.items()}

    # 合并显式传入的 cookies 与从 Set-Cookie 头解析出的 cookies
    cookies_map: dict[str, str] = parse_cookies_from_headers(
        raw_headers, response_data.get("set_cookie_headers")
    )
    if isinstance(response_data.get("cookies"), dict):
        for ck, cv in response_data["cookies"].items():
            cookies_map[str(ck)] = str(cv)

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

        elif source == "cookie":
            if not expression:
                logger.warning("Empty cookie name for var '%s'", var_name)
                continue
            cookie_name = str(expression).strip()
            if cookie_name in cookies_map:
                extracted[var_name] = cookies_map[cookie_name]
            else:
                logger.warning(
                    "Cookie '%s' not found when extracting var '%s'", cookie_name, var_name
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
