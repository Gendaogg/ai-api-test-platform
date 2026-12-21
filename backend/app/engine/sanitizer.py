import json
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

MASK_FULL = "***"
MIN_PARTIAL_MASK_LEN = 20

# 先按非字母数字（含 _ 和 -）切段，再按 camelCase 拆分，避免 _ 属于 \w 导致 \b 失效
_NON_ALNUM_SPLIT_RE = re.compile(r"[^A-Za-z0-9]+")
_CAMEL_SPLIT_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|$)|\d+")

# 仅描述元信息而非凭据本身的尾部词，避免误伤 token_type / cookie_name / password_min_length
_NON_SECRET_SUFFIX_WORDS = {
    "type",
    "expire",
    "expires",
    "expiry",
    "ttl",
    "at",
    "time",
    "length",
    "len",
    "count",
    "name",
    "names",
    "header",
    "scheme",
    "format",
    "status",
    "valid",
    "required",
    "configured",
    "masked",
}

# 必须完全打码（绝不暴露前后缀）的高危关键词
_FULL_MASK_WORDS = {
    "password",
    "passwd",
    "pwd",
    "passphrase",
    "secret",
    "credential",
    "credentials",
}

# 令牌/会话/签名类敏感词（长令牌可保留前4后4位便于排障识别是否变化，短值全打码）
_TOKEN_MASK_WORDS = {
    "token",
    "jwt",
    "apikey",
    "cookie",
    "session",
    "sessionid",
    "jsessionid",
    "authorization",
    "sign",
    "signature",
}

# 组合词敏感键（如 api_key / private_key / session_id）
_SENSITIVE_WORD_PAIRS: dict[tuple[str, str], str] = {
    ("private", "key"): "full",
    ("secret", "key"): "full",
    ("api", "key"): "token",
    ("access", "key"): "token",
    ("auth", "key"): "token",
    ("session", "id"): "token",
}

_AUTH_SCHEME_RE = re.compile(r"^\s*(Bearer|Basic|Digest|Token)(?:\s+(.*))?$", flags=re.IGNORECASE)
# 未渲染的模板占位符（如 {{token}} / {{$random_email}}）并非真实凭据，原样保留以便在报告中一眼暴露断链
_UNRENDERED_PLACEHOLDER_RE = re.compile(r"^\{\{\s*[a-zA-Z0-9_$][^}]*\}\}$")

# 截断 JSON 或纯文本兜底正则（仅在无法 json.loads 时触发）
_INLINE_JSON_SECRET_RE = re.compile(
    r'("(?P<key>[a-zA-Z0-9_\-]*(?:password|passwd|pwd|secret|token|api_key|apikey|session_id|private_key)[a-zA-Z0-9_\-]*)"\s*:\s*")(?P<val>(?:\\.|[^"\\])*)(")',
    flags=re.IGNORECASE,
)
_INLINE_BEARER_RE = re.compile(
    r"\b(Bearer|Basic)\s+([A-Za-z0-9._\-+/=]{6,})",
    flags=re.IGNORECASE,
)
_INLINE_QUERY_SECRET_RE = re.compile(
    r"([?&](?:api_key|apikey|token|access_token|secret|password|passwd|session_id)=)([^&\s'\"`]+)",
    flags=re.IGNORECASE,
)


def _split_key_words(key: str) -> list[str]:
    words: list[str] = []
    for segment in _NON_ALNUM_SPLIT_RE.split(str(key or "")):
        if not segment:
            continue
        words.extend(w.lower() for w in _CAMEL_SPLIT_RE.findall(segment))
    return words


def classify_sensitive_key(key: str) -> str | None:
    """判断字段名/参数名是否敏感，返回 'full' | 'token' | None。"""
    words = _split_key_words(key)
    if not words:
        return None

    # 跳过纯元信息字段（如 token_type / set_cookie_names / token_expires_at）
    if len(words) >= 2 and words[-1] in _NON_SECRET_SUFFIX_WORDS:
        return None

    word_set = set(words)
    if word_set & _FULL_MASK_WORDS:
        return "full"

    for i in range(len(words) - 1):
        pair_level = _SENSITIVE_WORD_PAIRS.get((words[i], words[i + 1]))
        if pair_level:
            return pair_level

    if word_set & _TOKEN_MASK_WORDS:
        return "token"

    return None


def mask_secret_value(value: Any, mode: str = "token") -> Any:
    """对单个敏感值打码：None、空串与未渲染的 {{var}} 占位符保持原样，避免掩盖缺失/断链缺陷。"""
    if value is None:
        return None
    if isinstance(value, str):
        if value == "":
            return ""
        stripped = value.strip()
        if _UNRENDERED_PLACEHOLDER_RE.fullmatch(stripped):
            return value
        auth_match = _AUTH_SCHEME_RE.match(value)
        if auth_match:
            scheme, cred = auth_match.group(1), (auth_match.group(2) or "").strip()
            if not cred:
                return value
            cred_mode = "full" if scheme.lower() == "basic" else mode
            return f"{scheme} {mask_secret_value(cred, mode=cred_mode)}"
        if mode == "full" or len(value) < MIN_PARTIAL_MASK_LEN:
            return MASK_FULL
        return f"{value[:4]}****{value[-4:]}"
    if isinstance(value, (int, float, bool)):
        return MASK_FULL
    if isinstance(value, list):
        return [mask_secret_value(item, mode=mode) for item in value]
    if isinstance(value, dict):
        return {k: mask_secret_value(v, mode=mode) for k, v in value.items()}
    return MASK_FULL


def _mask_cookie_header(value: str, is_set_cookie: bool = False) -> str:
    """对 Cookie / Set-Cookie 脱敏：保留 Cookie 名与安全属性，仅隐藏凭据值。"""
    if not value:
        return value

    parts = value.split(";")
    masked_parts: list[str] = []
    for idx, raw_part in enumerate(parts):
        part = raw_part.strip()
        if not part:
            continue
        # Set-Cookie 仅第 1 段是 name=value，后续 Path/HttpOnly/Secure/SameSite 全部原样保留
        if is_set_cookie and idx > 0:
            masked_parts.append(part)
            continue
        if "=" in part:
            ck_name, ck_val = part.split("=", 1)
            stripped_val = ck_val.strip()
            if not stripped_val:
                masked_val = ""
            elif _UNRENDERED_PLACEHOLDER_RE.fullmatch(stripped_val):
                masked_val = stripped_val
            else:
                masked_val = MASK_FULL
            masked_parts.append(f"{ck_name.strip()}={masked_val}")
        else:
            masked_parts.append(part)
    return "; ".join(masked_parts)


def mask_header_value(header_name: str, value: Any) -> Any:
    """按 HTTP Header 语义脱敏（保留 Authorization 方案名与 Set-Cookie 安全标记）。"""
    key_lower = str(header_name or "").strip().lower()
    if value is None or value == "":
        return value

    if isinstance(value, list):
        return [mask_header_value(header_name, item) for item in value]

    if not isinstance(value, str):
        level = classify_sensitive_key(header_name)
        return mask_secret_value(value, mode=level) if level else value

    if key_lower in ("authorization", "proxy-authorization"):
        match = _AUTH_SCHEME_RE.match(value)
        if match:
            scheme, cred = match.group(1), (match.group(2) or "")
            if not cred.strip():
                return value
            mode = "full" if scheme.lower() == "basic" else "token"
            return f"{scheme} {mask_secret_value(cred.strip(), mode=mode)}"
        return mask_secret_value(value, mode="token")

    if key_lower == "cookie":
        return _mask_cookie_header(value, is_set_cookie=False)

    if key_lower == "set-cookie":
        return _mask_cookie_header(value, is_set_cookie=True)

    level = classify_sensitive_key(header_name)
    if level:
        return mask_secret_value(value, mode=level)

    return value


def sanitize_headers(headers: dict[str, Any] | None) -> dict[str, Any]:
    """对请求/响应 Header 字典返回脱敏拷贝。"""
    if not isinstance(headers, dict):
        return {}
    return {k: mask_header_value(str(k), v) for k, v in headers.items()}


def sanitize_url(url: str | None) -> str | None:
    """对 URL Query 参数中的敏感键（如 ?api_key=...&token=...）打码，普通 URL 原样返回。"""
    if not url or not isinstance(url, str) or "?" not in url:
        return url

    parts = urlsplit(url)
    if not parts.query:
        return url

    pairs = parse_qsl(parts.query, keep_blank_values=True)
    changed = False
    sanitized_pairs: list[tuple[str, str]] = []
    for k, v in pairs:
        level = classify_sensitive_key(k)
        if level and v:
            sanitized_pairs.append((k, str(mask_secret_value(v, mode=level))))
            changed = True
        else:
            sanitized_pairs.append((k, v))

    if not changed:
        return url
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(sanitized_pairs), parts.fragment))


def sanitize_data(data: Any) -> Any:
    """递归脱敏 dict/list 中的敏感字段，不修改原对象。"""
    if isinstance(data, dict):
        result: dict[str, Any] = {}
        for k, v in data.items():
            level = classify_sensitive_key(str(k))
            if level:
                result[k] = mask_secret_value(v, mode=level)
            else:
                result[k] = sanitize_data(v)
        return result
    if isinstance(data, list):
        return [sanitize_data(item) for item in data]
    return data


def sanitize_request_snapshot(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    """对执行器生成的 request_snapshot 进行全字段脱敏。"""
    if not isinstance(snapshot, dict):
        return {}
    result: dict[str, Any] = {
        "method": snapshot.get("method"),
        "url": sanitize_url(snapshot.get("url")),
        "headers": sanitize_headers(snapshot.get("headers")),
        "params": sanitize_data(snapshot.get("params") or {}),
        "body": sanitize_data(snapshot.get("body")),
    }
    if "body_type" in snapshot:
        result["body_type"] = snapshot.get("body_type")
    if "path_params" in snapshot and snapshot.get("path_params"):
        result["path_params"] = sanitize_data(snapshot.get("path_params"))
    return result


def find_sensitive_keys(variables: dict[str, Any] | None) -> list[str]:
    """识别环境变量字典中属于敏感凭据的键名（按原序去重返回）。"""
    if not isinstance(variables, dict):
        return []
    return [str(k) for k in variables.keys() if classify_sensitive_key(str(k))]


def sanitize_env_variables(variables: dict[str, Any] | None) -> dict[str, Any]:
    """对环境变量字典中的敏感键值脱敏（供 viewer 角色服务端返回时强制打码）。"""
    if not isinstance(variables, dict):
        return {}
    return sanitize_data(variables)


def sanitize_text_secrets(text: str | None) -> str | None:
    """对纯文本、截断 JSON 或报错消息中的敏感凭据做兜底脱敏。"""
    if not text or not isinstance(text, str):
        return text

    def _replace_json_field(match: re.Match[str]) -> str:
        key = match.group("key")
        val = match.group("val")
        level = classify_sensitive_key(key)
        if not level or val == "":
            return match.group(0)
        return f"{match.group(1)}{mask_secret_value(val, mode=level)}{match.group(4)}"

    def _replace_bearer(match: re.Match[str]) -> str:
        scheme, cred = match.group(1), match.group(2)
        mode = "full" if scheme.lower() == "basic" else "token"
        return f"{scheme} {mask_secret_value(cred, mode=mode)}"

    cleaned = _INLINE_JSON_SECRET_RE.sub(_replace_json_field, text)
    cleaned = _INLINE_BEARER_RE.sub(_replace_bearer, cleaned)
    cleaned = _INLINE_QUERY_SECRET_RE.sub(rf"\1{MASK_FULL}", cleaned)
    return cleaned


def sanitize_response_body(raw_text: str | None) -> str | None:
    """优先按 JSON 结构精确脱敏响应体；非 JSON 或被截断文本降级走正则兜底脱敏。"""
    if not raw_text or not isinstance(raw_text, str):
        return raw_text

    try:
        parsed = json.loads(raw_text)
    except ValueError:
        return sanitize_text_secrets(raw_text)

    if isinstance(parsed, (dict, list)):
        sanitized = sanitize_data(parsed)
        if sanitized == parsed:
            return raw_text
        return json.dumps(sanitized, ensure_ascii=False)
    return raw_text


def sanitize_assertion_results(results: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """对断言明细中针对敏感 Header/Cookie/JSONPath 字段的期望值与实际值脱敏。"""
    if not isinstance(results, list):
        return []

    sanitized_list: list[dict[str, Any]] = []
    for item in results:
        if not isinstance(item, dict):
            sanitized_list.append(item)
            continue

        copied = dict(item)
        rule = item.get("rule")
        if isinstance(rule, dict):
            rule_copy = dict(rule)
            r_type = str(rule_copy.get("type", "")).lower()
            expr = str(rule_copy.get("expression") or "")
            sensitive_level: str | None = None
            if r_type == "cookie":
                sensitive_level = "token"
            elif r_type == "header":
                sensitive_level = classify_sensitive_key(expr)
            elif r_type == "jsonpath":
                # 取 JSONPath 末段字段名判断是否敏感（如 $.data.access_token -> access_token）
                tail = expr.rsplit(".", 1)[-1].split("[", 1)[0]
                sensitive_level = classify_sensitive_key(tail)

            if sensitive_level:
                op = str(rule_copy.get("operator", "")).lower()
                if op not in ("exists", "length_eq", "length_gt", "length_lt", "regex", "schema"):
                    if r_type == "header":
                        rule_copy["expected"] = mask_header_value(expr, rule_copy.get("expected"))
                    else:
                        rule_copy["expected"] = mask_secret_value(
                            rule_copy.get("expected"), mode=sensitive_level
                        )
                if r_type == "header":
                    copied["actual"] = mask_header_value(expr, copied.get("actual"))
                else:
                    copied["actual"] = mask_secret_value(copied.get("actual"), mode=sensitive_level)
                if isinstance(copied.get("message"), str) and copied["message"] != "Passed":
                    copied["message"] = sanitize_text_secrets(copied["message"])
            copied["rule"] = rule_copy
        sanitized_list.append(copied)
    return sanitized_list


def sanitize_log_for_ai(log_context: dict[str, Any]) -> dict[str, Any]:
    """在发送给外部大模型诊断前做纵深脱敏（兼容旧版未脱敏落库历史日志）。"""
    cleaned = dict(log_context)
    if "request_snapshot" in cleaned:
        cleaned["request_snapshot"] = sanitize_request_snapshot(cleaned.get("request_snapshot"))
    if "response_body" in cleaned:
        cleaned["response_body"] = sanitize_response_body(cleaned.get("response_body"))
    if "extracted_vars" in cleaned:
        cleaned["extracted_vars"] = sanitize_data(cleaned.get("extracted_vars"))
    if "assertion_results" in cleaned:
        cleaned["assertion_results"] = sanitize_assertion_results(cleaned.get("assertion_results"))
    if "error_message" in cleaned:
        cleaned["error_message"] = sanitize_text_secrets(cleaned.get("error_message"))
    return cleaned
