from dataclasses import dataclass, field
import json
import re
from typing import Any
from urllib.parse import urlparse

import yaml

SUPPORTED_HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options"}
MAX_REF_DEPTH = 10
MAX_RESPONSE_EXAMPLE_CHARS = 450
SINGLE_BRACE_PARAM_RE = re.compile(r"(?<!\{)\{([a-zA-Z0-9_]+)\}(?!\})")
COLON_PATH_PARAM_RE = re.compile(r"/:([a-zA-Z0-9_]+)(?=/|$)")


@dataclass
class ParsedEndpoint:
    """从 OpenAPI / Swagger / Postman 文档解析出的标准化接口定义。"""

    name: str
    method: str
    path: str
    headers_schema: dict[str, Any] = field(default_factory=dict)
    params_schema: dict[str, Any] = field(default_factory=dict)
    body_schema: Any = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    description: str | None = None


def load_spec_from_text(raw_text: str) -> dict[str, Any]:
    """将 JSON 或 YAML 文本安全解析为字典（严禁使用非安全的 yaml.load）。"""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Document content is empty")

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        try:
            parsed = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid JSON/YAML document: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ValueError("Document root must be a JSON/YAML object")
    return parsed


def extract_document_description(spec: dict[str, Any]) -> str | None:
    """提取 OpenAPI / Swagger / Postman 文档顶层的 info.description 全局说明。"""
    if not isinstance(spec, dict):
        return None
    info = spec.get("info")
    if not isinstance(info, dict):
        return None
    desc = info.get("description")
    if isinstance(desc, dict):
        desc = desc.get("content")
    if isinstance(desc, str) and desc.strip():
        return desc.strip()
    return None


def _convert_path_params_to_double_braces(path: str) -> str:
    """将 OpenAPI 的 {id} 或 Postman 的 :id 路径参数转为引擎变量占位符 {{id}}。"""
    converted = SINGLE_BRACE_PARAM_RE.sub(r"{{\1}}", path)
    converted = COLON_PATH_PARAM_RE.sub(r"/{{\1}}", converted)
    return converted


def _extract_server_base_path(spec: dict[str, Any]) -> str:
    """从 OpenAPI 3.x servers[0].url 或 Swagger 2.0 basePath 提取基础路径前缀（如 /api）。"""
    # OpenAPI 3.x: servers
    servers = spec.get("servers")
    if isinstance(servers, list) and servers:
        first = servers[0]
        raw_url = str(first.get("url", "")).strip() if isinstance(first, dict) else ""
        if raw_url:
            if raw_url.startswith("/"):
                path = raw_url.rstrip("/")
                return path if path and path != "/" else ""
            probe_url = raw_url if "://" in raw_url else f"http://{raw_url}"
            path = urlparse(probe_url).path.rstrip("/")
            return path if path and path != "/" else ""

    # Swagger 2.0: basePath
    base_path = spec.get("basePath")
    if isinstance(base_path, str):
        cleaned = base_path.strip().rstrip("/")
        if cleaned and cleaned != "/":
            return cleaned if cleaned.startswith("/") else f"/{cleaned}"

    return ""


def _join_base_path(base_path: str, raw_path: str) -> str:
    """将 base_path（如 /api）与接口 path 拼接，避免重复叠加。"""
    if not base_path:
        return raw_path
    normalized_base = base_path.rstrip("/")
    normalized_path = raw_path if raw_path.startswith("/") else f"/{raw_path}"
    if normalized_path == normalized_base or normalized_path.startswith(normalized_base + "/"):
        return normalized_path
    return f"{normalized_base}{normalized_path}"


def _resolve_ref(ref: str, spec: dict[str, Any]) -> dict[str, Any] | None:
    """解析文档内部的 JSON Pointer 引用，例如 '#/components/schemas/MockLoginRequest'。"""
    if not ref.startswith("#/"):
        return None

    parts = ref[2:].split("/")
    current: Any = spec
    for raw_part in parts:
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None

    return current if isinstance(current, dict) else None


def _deref_schema(
    schema: Any,
    spec: dict[str, Any],
    visited: frozenset[str] = frozenset(),
    depth: int = 0,
) -> dict[str, Any]:
    """展开顶层 $ref，返回目标 Schema 字典（带防环保护）。"""
    if not isinstance(schema, dict) or depth > MAX_REF_DEPTH:
        return {}
    if "$ref" in schema:
        ref = str(schema["$ref"])
        if ref in visited:
            return {}
        target = _resolve_ref(ref, spec)
        if not target:
            return {}
        return _deref_schema(target, spec, visited | {ref}, depth + 1)
    return schema


def _generate_smart_string_example(schema: dict[str, Any]) -> str:
    """根据 format / minLength / maxLength 生成合规的字符串示例值。"""
    fmt = str(schema.get("format", "")).lower()
    if fmt == "email":
        return "user@example.com"
    if fmt == "date-time":
        return "2026-01-01T00:00:00Z"
    if fmt == "date":
        return "2026-01-01"
    if fmt == "uuid":
        return "00000000-0000-0000-0000-000000000000"
    if fmt in ("uri", "url"):
        return "https://example.com"

    min_len = schema.get("minLength")
    max_len = schema.get("maxLength")
    if isinstance(min_len, int) or isinstance(max_len, int):
        target_min = min_len if isinstance(min_len, int) and min_len > 0 else 1
        target_max = max_len if isinstance(max_len, int) and max_len > 0 else max(target_min, 12)
        if target_min == 16 and target_max == 16:
            return "1234567890abcdef"
        target_len = min(max(target_min, 6), target_max)
        if target_len < target_min:
            target_len = target_min
        seed = "sample_text_1234567890abcdef"
        repeated = (seed * ((target_len // len(seed)) + 1))[:target_len]
        return repeated

    return "string"


def _build_example_from_schema(
    schema: Any,
    spec: dict[str, Any],
    visited: frozenset[str] = frozenset(),
    depth: int = 0,
) -> Any:
    """递归展开 JSON Schema（含 $ref / allOf / anyOf / oneOf）并构造直观合规示例值。"""
    if not isinstance(schema, dict) or depth > MAX_REF_DEPTH:
        return {}

    if "$ref" in schema:
        ref = str(schema["$ref"])
        if ref in visited:
            return {}
        target = _resolve_ref(ref, spec)
        if not target:
            return {}
        return _build_example_from_schema(target, spec, visited | {ref}, depth + 1)

    if "example" in schema:
        return schema["example"]
    if isinstance(schema.get("examples"), list) and schema["examples"]:
        return schema["examples"][0]
    if "default" in schema:
        return schema["default"]

    if "allOf" in schema and isinstance(schema["allOf"], list):
        merged: dict[str, Any] = {}
        for sub in schema["allOf"]:
            sub_example = _build_example_from_schema(sub, spec, visited, depth + 1)
            if isinstance(sub_example, dict):
                merged.update(sub_example)
        return merged

    for union_key in ("anyOf", "oneOf"):
        if union_key in schema and isinstance(schema[union_key], list):
            non_null = [
                sub
                for sub in schema[union_key]
                if not (isinstance(sub, dict) and sub.get("type") == "null")
            ]
            chosen = non_null[0] if non_null else (schema[union_key][0] if schema[union_key] else {})
            return _build_example_from_schema(chosen, spec, visited, depth + 1)

    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]

    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        non_null_types = [t for t in schema_type if t != "null"]
        schema_type = non_null_types[0] if non_null_types else None

    if schema_type == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        if not isinstance(props, dict):
            return {}
        return {
            prop_name: _build_example_from_schema(prop_schema, spec, visited, depth + 1)
            for prop_name, prop_schema in props.items()
        }

    if schema_type == "array":
        items = schema.get("items")
        if not items:
            return []
        return [_build_example_from_schema(items, spec, visited, depth + 1)]

    if schema_type == "string":
        return _generate_smart_string_example(schema)
    if schema_type == "integer":
        return schema.get("minimum", 0) if isinstance(schema.get("minimum"), int) else 0
    if schema_type == "number":
        return float(schema["minimum"]) if isinstance(schema.get("minimum"), (int, float)) else 0.0
    if schema_type == "boolean":
        return False

    return {}


def _extract_security_info(
    operation: dict[str, Any],
    spec: dict[str, Any],
) -> tuple[dict[str, str], list[str]]:
    """解析全类型 securitySchemes（Bearer / Basic / apiKey in cookie|header|query），尊重 security: []。"""
    if "security" in operation:
        security_reqs = operation.get("security")
        if isinstance(security_reqs, list) and len(security_reqs) == 0:
            return {}, ["免鉴权"]
    else:
        security_reqs = spec.get("security")

    if not isinstance(security_reqs, list) or not security_reqs:
        return {}, []

    schemes = (
        (spec.get("components") or {}).get("securitySchemes")
        or spec.get("securityDefinitions")
        or {}
    )
    if not isinstance(schemes, dict):
        return {}, []

    auto_headers: dict[str, str] = {}
    notes: list[str] = []

    for req in security_reqs:
        if not isinstance(req, dict):
            continue
        for scheme_name in req:
            scheme_def = schemes.get(scheme_name) or {}
            if not isinstance(scheme_def, dict):
                continue
            s_type = str(scheme_def.get("type", "")).lower()
            s_scheme = str(scheme_def.get("scheme", "")).lower()
            s_in = str(scheme_def.get("in", "")).lower()
            s_name = str(scheme_def.get("name", "")).strip()

            if s_type == "http" and s_scheme == "bearer":
                auto_headers.setdefault("Authorization", "Bearer {{token}}")
                notes.append("Bearer Token (Authorization)")
            elif s_type == "http" and s_scheme == "basic":
                auto_headers.setdefault("Authorization", "Basic {{basic_auth}}")
                notes.append("HTTP Basic (Authorization)")
            elif s_type == "apikey" and s_in == "cookie" and s_name:
                auto_headers.setdefault("Cookie", f"{s_name}={{{{session_id}}}}")
                notes.append(f"Cookie ({s_name})")
            elif s_type == "apikey" and s_in == "header" and s_name:
                auto_headers.setdefault(s_name, "{{api_key}}")
                notes.append(f"Header ({s_name})")
            elif s_type == "apikey" and s_in == "query" and s_name:
                notes.append(f"Query ({s_name})")

    # 去重保序
    unique_notes = list(dict.fromkeys(notes))
    return auto_headers, unique_notes


def _format_field_constraint(schema: dict[str, Any], spec: dict[str, Any]) -> str:
    """将单个字段的类型、长度、数值范围、format、enum 浓缩为可读短标签。"""
    resolved = _deref_schema(schema, spec)
    parts: list[str] = []

    s_type = resolved.get("type")
    if isinstance(s_type, list):
        s_type = "/".join(str(t) for t in s_type)
    if s_type:
        parts.append(str(s_type))

    if resolved.get("format"):
        parts.append(f"format={resolved['format']}")

    min_len = resolved.get("minLength")
    max_len = resolved.get("maxLength")
    if min_len is not None or max_len is not None:
        parts.append(f"长度 {min_len if min_len is not None else ''}~{max_len if max_len is not None else ''}")

    minimum = resolved.get("minimum")
    maximum = resolved.get("maximum")
    if minimum is not None or maximum is not None:
        parts.append(f"范围 {minimum if minimum is not None else ''}~{maximum if maximum is not None else ''}")

    if isinstance(resolved.get("enum"), list) and resolved["enum"]:
        enum_vals = "/".join(str(v) for v in resolved["enum"][:10])
        parts.append(f"enum=[{enum_vals}]")

    if resolved.get("pattern"):
        parts.append(f"pattern={resolved['pattern']}")

    return ", ".join(parts)


def _summarize_body_constraints(schema: Any, spec: dict[str, Any]) -> list[str]:
    """提取请求体 Schema 的必填字段和字段校验约束（供 AI 精准生成边界用例）。"""
    resolved = _deref_schema(schema, spec)
    if not resolved:
        return []

    required_fields: list[str] = []
    props: dict[str, Any] = {}

    if isinstance(resolved.get("allOf"), list):
        for sub in resolved["allOf"]:
            sub_res = _deref_schema(sub, spec)
            required_fields.extend(sub_res.get("required") or [])
            if isinstance(sub_res.get("properties"), dict):
                props.update(sub_res["properties"])
    else:
        required_fields.extend(resolved.get("required") or [])
        if isinstance(resolved.get("properties"), dict):
            props.update(resolved["properties"])

    if not props and not required_fields:
        return []

    req_set = set(required_fields)
    lines: list[str] = []
    if required_fields:
        lines.append(f"必填字段: {', '.join(dict.fromkeys(str(r) for r in required_fields))}")

    for field_name, field_schema in props.items():
        if not isinstance(field_schema, dict):
            continue
        constraint = _format_field_constraint(field_schema, spec)
        field_desc = str(field_schema.get("description", "")).strip()
        req_tag = "必填" if field_name in req_set else "可选"
        detail = f"{req_tag}, {constraint}" if constraint else req_tag
        if field_desc:
            lines.append(f"- {field_name} ({detail}): {field_desc}")
        else:
            lines.append(f"- {field_name} ({detail})")

    return lines


def _summarize_parameters(resolved_params: list[dict[str, Any]], spec: dict[str, Any]) -> list[str]:
    """汇总 path / query / header 参数的必填与校验约束。"""
    lines: list[str] = []
    for param in resolved_params:
        param_in = str(param.get("in", "")).lower()
        if param_in not in ("path", "query", "header"):
            continue
        name = param.get("name")
        if not name:
            continue
        req_tag = "必填" if param.get("required") else "可选"
        schema = param.get("schema") if isinstance(param.get("schema"), dict) else param
        constraint = _format_field_constraint(schema, spec)
        desc = str(param.get("description", "")).strip()
        meta = f"{req_tag}, {constraint}" if constraint else req_tag
        entry = f"- {name} [{param_in}] ({meta})"
        if desc:
            entry += f": {desc}"
        lines.append(entry)
    return lines


def _summarize_responses(operation: dict[str, Any], spec: dict[str, Any]) -> list[str]:
    """展开 OpenAPI/Swagger 的所有预期响应状态码、说明、响应头与响应体结构。"""
    responses = operation.get("responses")
    if not isinstance(responses, dict) or not responses:
        return []

    lines: list[str] = []
    for status_code, raw_resp in responses.items():
        if not isinstance(raw_resp, dict):
            continue
        resp = _deref_schema(raw_resp, spec) if "$ref" in raw_resp else raw_resp
        desc = str(resp.get("description", "")).strip()

        # 提取响应头键名（如 Set-Cookie）
        resp_headers = resp.get("headers")
        header_names = list(resp_headers.keys()) if isinstance(resp_headers, dict) else []

        # 提取响应体 Schema 示例（兼容 OpenAPI 3.x content 与 Swagger 2.0 schema）
        body_example: Any = None
        content = resp.get("content")
        if isinstance(content, dict) and content:
            media = content.get("application/json") or next(iter(content.values()))
            if isinstance(media, dict):
                if "example" in media:
                    body_example = media["example"]
                elif media.get("schema"):
                    body_example = _build_example_from_schema(media["schema"], spec)
        elif resp.get("schema"):
            body_example = _build_example_from_schema(resp["schema"], spec)

        line = f"- HTTP {status_code}"
        if desc:
            line += f" ({desc})"
        if header_names:
            line += f" [响应头: {', '.join(str(h) for h in header_names)}]"
        if body_example is not None and body_example != {}:
            serialized = json.dumps(body_example, ensure_ascii=False)
            if len(serialized) > MAX_RESPONSE_EXAMPLE_CHARS:
                serialized = serialized[:MAX_RESPONSE_EXAMPLE_CHARS] + "..."
            line += f": {serialized}"
        lines.append(line)

    return lines


def _extract_openapi3_body_and_schema(
    operation: dict[str, Any],
    spec: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """解析 OpenAPI 3.x 的 requestBody 示例与原始 Schema。"""
    request_body = operation.get("requestBody")
    if not isinstance(request_body, dict):
        return {}, None

    if "$ref" in request_body:
        request_body = _resolve_ref(str(request_body["$ref"]), spec) or {}

    content = request_body.get("content")
    if not isinstance(content, dict) or not content:
        return {}, None

    media = content.get("application/json") or next(iter(content.values()))
    if not isinstance(media, dict):
        return {}, None

    schema = media.get("schema") if isinstance(media.get("schema"), dict) else None

    if "example" in media and isinstance(media["example"], dict):
        return media["example"], schema

    if isinstance(media.get("examples"), dict) and media["examples"]:
        first_example = next(iter(media["examples"].values()))
        if isinstance(first_example, dict) and isinstance(first_example.get("value"), dict):
            return first_example["value"], schema

    if not schema:
        return {}, None

    example = _build_example_from_schema(schema, spec)
    return (example if isinstance(example, dict) else {"value": example}), schema


def _build_rich_description(
    original_desc: str | None,
    tags: list[str],
    auth_notes: list[str],
    param_lines: list[str],
    body_constraint_lines: list[str],
    response_lines: list[str],
) -> str | None:
    """将文档中的鉴权、参数/字段约束与预期响应组装为紧凑结构化契约说明。"""
    sections: list[str] = []
    if original_desc and original_desc.strip():
        sections.append(original_desc.strip())

    meta_parts: list[str] = []
    if tags:
        meta_parts.append(f"所属模块: {', '.join(tags)}")
    if auth_notes:
        meta_parts.append(f"鉴权: {', '.join(auth_notes)}")
    if meta_parts:
        sections.append(" | ".join(meta_parts))

    if param_lines:
        sections.append("【参数约束】\n" + "\n".join(param_lines))

    if body_constraint_lines:
        sections.append("【请求体约束】\n" + "\n".join(body_constraint_lines))

    if response_lines:
        sections.append("【预期响应】\n" + "\n".join(response_lines))

    return "\n\n".join(sections) if sections else None


def parse_openapi_spec(
    spec: dict[str, Any],
    path_prefix: str | None = None,
    convert_path_params: bool = False,
    include_server_base_path: bool = True,
) -> list[ParsedEndpoint]:
    """解析 OpenAPI 3.x 或 Swagger 2.0 字典，保留完整鉴权、字段约束与预期响应契约。"""
    if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict):
        raise ValueError("Invalid OpenAPI/Swagger document: missing 'paths' object")

    base_path = _extract_server_base_path(spec) if include_server_base_path else ""
    parsed_list: list[ParsedEndpoint] = []
    paths: dict[str, Any] = spec["paths"]

    for raw_path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue

        joined_path = _join_base_path(base_path, raw_path)
        if path_prefix and not (joined_path.startswith(path_prefix) or raw_path.startswith(path_prefix)):
            continue

        path = _convert_path_params_to_double_braces(joined_path) if convert_path_params else joined_path
        path_level_params = path_item.get("parameters") or []

        for raw_method, operation in path_item.items():
            method_lower = str(raw_method).lower()
            if method_lower not in SUPPORTED_HTTP_METHODS or not isinstance(operation, dict):
                continue

            method = method_lower.upper()
            summary = operation.get("summary") or operation.get("operationId") or f"{method} {path}"
            name = str(summary).strip()[:150]
            raw_desc = str(operation["description"]) if operation.get("description") is not None else None
            tags = [str(t) for t in (operation.get("tags") or []) if t]

            headers_schema: dict[str, Any] = {}
            params_schema: dict[str, Any] = {}
            body_schema: dict[str, Any] = {}
            body_raw_schema: dict[str, Any] | None = None

            resolved_params: list[dict[str, Any]] = []
            all_params = list(path_level_params) + list(operation.get("parameters") or [])
            for raw_param in all_params:
                if not isinstance(raw_param, dict):
                    continue
                param = (
                    _resolve_ref(str(raw_param["$ref"]), spec)
                    if "$ref" in raw_param
                    else raw_param
                )
                if not isinstance(param, dict):
                    continue
                resolved_params.append(param)

                param_in = str(param.get("in", "")).lower()
                param_name = param.get("name")
                if not param_name:
                    continue

                if param_in == "header":
                    schema = param.get("schema") or param
                    headers_schema[str(param_name)] = _build_example_from_schema(schema, spec)
                elif param_in == "query":
                    schema = param.get("schema") or param
                    params_schema[str(param_name)] = _build_example_from_schema(schema, spec)
                elif param_in == "body":
                    body_raw_schema = param.get("schema") if isinstance(param.get("schema"), dict) else None
                    example = _build_example_from_schema(body_raw_schema or {}, spec)
                    body_schema = example if isinstance(example, dict) else {"value": example}

            if not body_schema and body_raw_schema is None:
                body_schema, body_raw_schema = _extract_openapi3_body_and_schema(operation, spec)

            # 自动注入安全方案对应的鉴权请求头（Bearer / Cookie / Header API Key），尊重 security: []
            auto_headers, auth_notes = _extract_security_info(operation, spec)
            existing_header_keys_lower = {k.lower() for k in headers_schema}
            for hk, hv in auto_headers.items():
                if hk.lower() not in existing_header_keys_lower:
                    headers_schema[hk] = hv

            # 组装完整 AI 友好的接口契约描述
            param_lines = _summarize_parameters(resolved_params, spec)
            body_constraint_lines = (
                _summarize_body_constraints(body_raw_schema, spec) if body_raw_schema else []
            )
            response_lines = _summarize_responses(operation, spec)
            rich_description = _build_rich_description(
                original_desc=raw_desc,
                tags=tags,
                auth_notes=auth_notes,
                param_lines=param_lines,
                body_constraint_lines=body_constraint_lines,
                response_lines=response_lines,
            )

            parsed_list.append(
                ParsedEndpoint(
                    name=name,
                    method=method,
                    path=path,
                    headers_schema=headers_schema,
                    params_schema=params_schema,
                    body_schema=body_schema,
                    tags=tags,
                    description=rich_description,
                )
            )

    return parsed_list


def _extract_postman_path_and_query(url_obj: Any) -> tuple[str, dict[str, Any]]:
    """从 Postman request.url（字符串或结构化对象）中提取路径与 Query 参数。"""
    params: dict[str, Any] = {}
    if isinstance(url_obj, str):
        parsed = urlparse(url_obj)
        path = parsed.path or url_obj
        if not path.startswith("/"):
            path = "/" + path.lstrip("/")
        return path, params

    if not isinstance(url_obj, dict):
        return "/", params

    for q in url_obj.get("query") or []:
        if isinstance(q, dict) and q.get("key") and not q.get("disabled"):
            params[str(q["key"])] = q.get("value", "")

    path_parts = url_obj.get("path")
    if isinstance(path_parts, list) and path_parts:
        path = "/" + "/".join(str(p).strip("/") for p in path_parts if str(p) != "")
        return path, params

    raw_url = str(url_obj.get("raw", "")).strip()
    if raw_url:
        cleaned = re.sub(r"^\{\{[^}]+\}\}", "", raw_url)
        parsed = urlparse(cleaned)
        path = parsed.path or "/"
        if not path.startswith("/"):
            path = "/" + path
        return path, params

    return "/", params


def parse_postman_collection(
    collection: dict[str, Any],
    path_prefix: str | None = None,
    convert_path_params: bool = False,
) -> list[ParsedEndpoint]:
    """递归解析 Postman Collection v2.0 / v2.1 JSON（支持多层文件夹嵌套）。"""
    items = collection.get("item")
    if not isinstance(items, list):
        raise ValueError("Invalid Postman Collection: missing 'item' list")

    collection_auth = collection.get("auth") if isinstance(collection.get("auth"), dict) else None
    parsed_list: list[ParsedEndpoint] = []

    def _walk(nodes: list[Any], folder_prefix: str = "") -> None:
        for node in nodes:
            if not isinstance(node, dict):
                continue

            if isinstance(node.get("item"), list):
                folder_name = str(node.get("name", "")).strip()
                next_prefix = f"{folder_prefix}/{folder_name}".strip("/") if folder_name else folder_prefix
                _walk(node["item"], next_prefix)
                continue

            req = node.get("request")
            if not isinstance(req, dict):
                continue

            method = str(req.get("method", "GET")).strip().upper()
            if method.lower() not in SUPPORTED_HTTP_METHODS:
                continue

            raw_path, params_schema = _extract_postman_path_and_query(req.get("url"))
            if path_prefix and not raw_path.startswith(path_prefix):
                continue
            path = _convert_path_params_to_double_braces(raw_path) if convert_path_params else raw_path

            headers_schema: dict[str, Any] = {}
            for h in req.get("header") or []:
                if isinstance(h, dict) and h.get("key") and not h.get("disabled"):
                    headers_schema[str(h["key"])] = h.get("value", "")

            auth = req.get("auth") if isinstance(req.get("auth"), dict) else collection_auth
            if auth and str(auth.get("type", "")).lower() == "bearer":
                if not any(k.lower() == "authorization" for k in headers_schema):
                    headers_schema["Authorization"] = "Bearer {{token}}"

            body_schema: dict[str, Any] = {}
            body = req.get("body")
            if isinstance(body, dict) and body.get("mode") == "raw":
                raw_body = str(body.get("raw", "")).strip()
                if raw_body:
                    try:
                        loaded = json.loads(raw_body)
                        body_schema = loaded if isinstance(loaded, dict) else {"value": loaded}
                    except json.JSONDecodeError:
                        body_schema = {}

            raw_name = str(node.get("name") or f"{method} {path}").strip()
            full_name = f"[{folder_prefix}] {raw_name}" if folder_prefix else raw_name
            desc = req.get("description")
            if isinstance(desc, dict):
                desc = desc.get("content")

            parsed_list.append(
                ParsedEndpoint(
                    name=full_name[:150],
                    method=method,
                    path=path,
                    headers_schema=headers_schema,
                    params_schema=params_schema,
                    body_schema=body_schema,
                    tags=[folder_prefix] if folder_prefix else [],
                    description=str(desc) if desc is not None else None,
                )
            )

    _walk(items)
    return parsed_list


def parse_api_document(
    spec: dict[str, Any],
    path_prefix: str | None = None,
    convert_path_params: bool = False,
    include_server_base_path: bool = True,
) -> tuple[list[ParsedEndpoint], str]:
    """自动识别 OpenAPI 3.x / Swagger 2.0 / Postman Collection 并解析返回 (endpoints, format)。"""
    if not isinstance(spec, dict):
        raise ValueError("Invalid API document: root must be an object")

    if isinstance(spec.get("paths"), dict):
        fmt = "swagger" if str(spec.get("swagger", "")).startswith("2") else "openapi"
        return (
            parse_openapi_spec(
                spec,
                path_prefix=path_prefix,
                convert_path_params=convert_path_params,
                include_server_base_path=include_server_base_path,
            ),
            fmt,
        )

    if isinstance(spec.get("item"), list):
        return (
            parse_postman_collection(
                spec,
                path_prefix=path_prefix,
                convert_path_params=convert_path_params,
            ),
            "postman",
        )

    raise ValueError(
        "Unsupported API document format: expected OpenAPI/Swagger ('paths') or Postman Collection ('item')"
    )
