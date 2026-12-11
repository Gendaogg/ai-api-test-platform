from dataclasses import dataclass, field
import json
import re
from typing import Any
from urllib.parse import urlparse

import yaml

SUPPORTED_HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options"}
MAX_REF_DEPTH = 10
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
    body_schema: dict[str, Any] = field(default_factory=dict)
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


def _convert_path_params_to_double_braces(path: str) -> str:
    """将 OpenAPI 的 {id} 或 Postman 的 :id 路径参数转为引擎变量占位符 {{id}}。"""
    converted = SINGLE_BRACE_PARAM_RE.sub(r"{{\1}}", path)
    converted = COLON_PATH_PARAM_RE.sub(r"/{{\1}}", converted)
    return converted


def _resolve_ref(ref: str, spec: dict[str, Any]) -> dict[str, Any] | None:
    """解析文档内部的 JSON Pointer 引用，例如 '#/components/schemas/MockLoginRequest'。"""
    if not ref.startswith("#/"):
        return None

    parts = ref[2:].split("/")
    current: Any = spec
    for raw_part in parts:
        # 按 RFC 6901 反转义 JSON Pointer 特殊字符
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None

    return current if isinstance(current, dict) else None


def _build_example_from_schema(
    schema: Any,
    spec: dict[str, Any],
    visited: frozenset[str] = frozenset(),
    depth: int = 0,
) -> Any:
    """递归展开 JSON Schema（含 $ref / allOf / anyOf / oneOf）并构造直观示例值。"""
    if not isinstance(schema, dict) or depth > MAX_REF_DEPTH:
        return {}

    # 1. 处理 $ref 引用，使用 visited 集合防止循环引用导致死递归
    if "$ref" in schema:
        ref = str(schema["$ref"])
        if ref in visited:
            return {}
        target = _resolve_ref(ref, spec)
        if not target:
            return {}
        return _build_example_from_schema(target, spec, visited | {ref}, depth + 1)

    # 2. 若字段本身带了明确示例或默认值，优先直接使用（如 examples=["tester01"]）
    if "example" in schema:
        return schema["example"]
    if isinstance(schema.get("examples"), list) and schema["examples"]:
        return schema["examples"][0]
    if "default" in schema:
        return schema["default"]

    # 3. 兼容 Pydantic v2 / OpenAPI 3.1 常见的组合关键字
    if "allOf" in schema and isinstance(schema["allOf"], list):
        merged: dict[str, Any] = {}
        for sub in schema["allOf"]:
            sub_example = _build_example_from_schema(sub, spec, visited, depth + 1)
            if isinstance(sub_example, dict):
                merged.update(sub_example)
        return merged

    for union_key in ("anyOf", "oneOf"):
        if union_key in schema and isinstance(schema[union_key], list):
            # 跳过 {"type": "null"}，挑第一个有实际意义的分支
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
        return "string"
    if schema_type == "integer":
        return 0
    if schema_type == "number":
        return 0.0
    if schema_type == "boolean":
        return False

    return {}


def _uses_bearer_security(operation: dict[str, Any], spec: dict[str, Any]) -> bool:
    """检查接口是否声明了 HTTP Bearer 鉴权方案（如 FastAPI 的 HTTPBearer）。"""
    security_reqs = operation.get("security")
    if security_reqs is None:
        security_reqs = spec.get("security")
    if not isinstance(security_reqs, list):
        return False

    schemes = (
        (spec.get("components") or {}).get("securitySchemes")
        or spec.get("securityDefinitions")
        or {}
    )
    if not isinstance(schemes, dict):
        return False

    for req in security_reqs:
        if not isinstance(req, dict):
            continue
        for scheme_name in req:
            scheme_def = schemes.get(scheme_name) or {}
            if not isinstance(scheme_def, dict):
                continue
            if (
                str(scheme_def.get("type", "")).lower() == "http"
                and str(scheme_def.get("scheme", "")).lower() == "bearer"
            ):
                return True
    return False


def _extract_openapi3_body(operation: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """解析 OpenAPI 3.x 的 requestBody 示例（支持 example / examples / schema）。"""
    request_body = operation.get("requestBody")
    if not isinstance(request_body, dict):
        return {}

    if "$ref" in request_body:
        request_body = _resolve_ref(str(request_body["$ref"]), spec) or {}

    content = request_body.get("content")
    if not isinstance(content, dict) or not content:
        return {}

    media = content.get("application/json") or next(iter(content.values()))
    if not isinstance(media, dict):
        return {}

    if "example" in media and isinstance(media["example"], dict):
        return media["example"]

    if isinstance(media.get("examples"), dict) and media["examples"]:
        first_example = next(iter(media["examples"].values()))
        if isinstance(first_example, dict) and isinstance(first_example.get("value"), dict):
            return first_example["value"]

    schema = media.get("schema")
    if not schema:
        return {}

    example = _build_example_from_schema(schema, spec)
    return example if isinstance(example, dict) else {"value": example}


def parse_openapi_spec(
    spec: dict[str, Any],
    path_prefix: str | None = None,
    convert_path_params: bool = False,
) -> list[ParsedEndpoint]:
    """解析 OpenAPI 3.x 或 Swagger 2.0 字典，返回标准化接口列表。"""
    if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict):
        raise ValueError("Invalid OpenAPI/Swagger document: missing 'paths' object")

    parsed_list: list[ParsedEndpoint] = []
    paths: dict[str, Any] = spec["paths"]

    for raw_path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        if path_prefix and not raw_path.startswith(path_prefix):
            continue

        path = _convert_path_params_to_double_braces(raw_path) if convert_path_params else raw_path
        path_level_params = path_item.get("parameters") or []

        for raw_method, operation in path_item.items():
            method_lower = str(raw_method).lower()
            if method_lower not in SUPPORTED_HTTP_METHODS or not isinstance(operation, dict):
                continue

            method = method_lower.upper()
            summary = operation.get("summary") or operation.get("operationId") or f"{method} {path}"
            name = str(summary).strip()[:150]
            description = operation.get("description")

            headers_schema: dict[str, Any] = {}
            params_schema: dict[str, Any] = {}
            body_schema: dict[str, Any] = {}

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
                    example = _build_example_from_schema(param.get("schema") or {}, spec)
                    body_schema = example if isinstance(example, dict) else {"value": example}

            if not body_schema:
                body_schema = _extract_openapi3_body(operation, spec)

            if _uses_bearer_security(operation, spec) and "Authorization" not in headers_schema:
                headers_schema["Authorization"] = "Bearer {{token}}"

            parsed_list.append(
                ParsedEndpoint(
                    name=name,
                    method=method,
                    path=path,
                    headers_schema=headers_schema,
                    params_schema=params_schema,
                    body_schema=body_schema,
                    description=str(description) if description is not None else None,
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
        # 去掉 {{base_url}} 等前缀再解析路径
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

            # 若包含子 item，则是 Postman 文件夹，递归展开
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
                    description=str(desc) if desc is not None else None,
                )
            )

    _walk(items)
    return parsed_list


def parse_api_document(
    spec: dict[str, Any],
    path_prefix: str | None = None,
    convert_path_params: bool = False,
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
