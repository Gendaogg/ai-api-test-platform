from dataclasses import dataclass, field
from typing import Any

SUPPORTED_HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options"}
MAX_REF_DEPTH = 10


@dataclass
class ParsedEndpoint:
    """从 OpenAPI / Swagger 文档解析出的标准化接口定义。"""

    name: str
    method: str
    path: str
    headers_schema: dict[str, Any] = field(default_factory=dict)
    params_schema: dict[str, Any] = field(default_factory=dict)
    body_schema: dict[str, Any] = field(default_factory=dict)
    description: str | None = None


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

    # OpenAPI 3.x: components.securitySchemes; Swagger 2.0: securityDefinitions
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
    """解析 OpenAPI 3.x 的 requestBody 示例。"""
    request_body = operation.get("requestBody")
    if not isinstance(request_body, dict):
        return {}

    if "$ref" in request_body:
        request_body = _resolve_ref(str(request_body["$ref"]), spec) or {}

    content = request_body.get("content")
    if not isinstance(content, dict) or not content:
        return {}

    # 优先读取 application/json，其次降级为第一个媒体类型
    media = content.get("application/json") or next(iter(content.values()))
    if not isinstance(media, dict):
        return {}

    if "example" in media and isinstance(media["example"], dict):
        return media["example"]

    schema = media.get("schema")
    if not schema:
        return {}

    example = _build_example_from_schema(schema, spec)
    return example if isinstance(example, dict) else {"value": example}


def parse_openapi_spec(
    spec: dict[str, Any],
    path_prefix: str | None = None,
) -> list[ParsedEndpoint]:
    """解析 OpenAPI 3.x 或 Swagger 2.0 JSON 文档，返回标准化接口列表。

    Args:
        spec: 已反序列化的 OpenAPI/Swagger JSON 字典。
        path_prefix: 可选路径前缀过滤（如 '/api/mock-target'），不传则解析全部接口。
    """
    if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict):
        raise ValueError("Invalid OpenAPI/Swagger document: missing 'paths' object")

    parsed_list: list[ParsedEndpoint] = []
    paths: dict[str, Any] = spec["paths"]

    for path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        if path_prefix and not path.startswith(path_prefix):
            continue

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

            # 合并 path 级与 operation 级参数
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
                    # 兼容 Swagger 2.0 的 body 参数写法
                    example = _build_example_from_schema(param.get("schema") or {}, spec)
                    body_schema = example if isinstance(example, dict) else {"value": example}

            # OpenAPI 3.x 的 requestBody
            if not body_schema:
                body_schema = _extract_openapi3_body(operation, spec)

            # 若声明了 HTTP Bearer 鉴权，自动补上 Authorization 占位符提示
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
