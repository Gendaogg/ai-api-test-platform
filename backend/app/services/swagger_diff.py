from typing import Any

from app.services.swagger_parser import ParsedEndpoint


def _type_label(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _flatten_schema_fields(data: Any, prefix: str = "") -> dict[str, str]:
    """将示例 JSON Schema 递归展平为 {字段路径: 类型标签}，便于结构化 Diff。"""
    result: dict[str, str] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            path = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, dict) and v:
                result[path] = "object"
                result.update(_flatten_schema_fields(v, path))
            elif isinstance(v, list):
                result[path] = "array"
                if v and isinstance(v[0], dict):
                    result.update(_flatten_schema_fields(v[0], f"{path}[]"))
            else:
                result[path] = _type_label(v)
    return result


def _compare_dict_section(
    area: str,
    old_dict: dict[str, Any] | None,
    new_dict: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    old_flat = _flatten_schema_fields(old_dict or {})
    new_flat = _flatten_schema_fields(new_dict or {})
    changes: list[dict[str, Any]] = []

    for field in sorted(set(new_flat) - set(old_flat)):
        changes.append(
            {
                "area": area,
                "field": field,
                "change_type": "added",
                "breaking": False,
                "detail": f"新增字段 {field} ({new_flat[field]})",
            }
        )

    for field in sorted(set(old_flat) - set(new_flat)):
        changes.append(
            {
                "area": area,
                "field": field,
                "change_type": "removed",
                "breaking": True,
                "detail": f"移除字段 {field} (原类型 {old_flat[field]})",
            }
        )

    for field in sorted(set(old_flat) & set(new_flat)):
        if old_flat[field] != new_flat[field]:
            changes.append(
                {
                    "area": area,
                    "field": field,
                    "change_type": "type_changed",
                    "breaking": True,
                    "detail": f"字段 {field} 类型变更: {old_flat[field]} -> {new_flat[field]}",
                }
            )

    return changes


def _extract_contract_sections(description: str | None) -> dict[str, str]:
    """从 rich_description 中提取鉴权/参数约束/请求体约束/预期响应关键段落。"""
    text = (description or "").strip()
    if not text:
        return {}
    sections: dict[str, str] = {}
    for line in text.splitlines():
        if "鉴权:" in line:
            sections["auth"] = line.strip()
            break
    for marker, key in (
        ("【参数约束】", "params_constraints"),
        ("【请求体约束】", "body_constraints"),
        ("【预期响应】", "responses"),
    ):
        idx = text.find(marker)
        if idx != -1:
            end = text.find("\n\n【", idx + len(marker))
            sections[key] = (text[idx:end] if end != -1 else text[idx:]).strip()
    return sections


def compute_endpoint_diff(
    existing_endpoints: list[dict[str, Any]],
    incoming_endpoints: list[ParsedEndpoint],
    cases_by_endpoint_id: dict[int, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """比对项目存量接口与新导入契约，输出新增/变更/移除接口及受影响存量用例清单。"""
    cases_map = cases_by_endpoint_id or {}
    existing_by_key = {
        (str(ep["method"]).upper(), str(ep["path"])): ep for ep in existing_endpoints
    }
    incoming_by_key = {(ep.method.upper(), ep.path): ep for ep in incoming_endpoints}

    added: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    unchanged_count = 0
    impacted_case_ids: set[int] = set()

    # 1. 新增 & 修改
    for key, inc in incoming_by_key.items():
        old = existing_by_key.get(key)
        if old is None:
            added.append(
                {
                    "name": inc.name,
                    "method": inc.method,
                    "path": inc.path,
                    "description": inc.description,
                }
            )
            continue

        changes: list[dict[str, Any]] = []
        changes.extend(_compare_dict_section("headers", old.get("headers_schema"), inc.headers_schema))
        changes.extend(_compare_dict_section("params", old.get("params_schema"), inc.params_schema))
        changes.extend(_compare_dict_section("body", old.get("body_schema"), inc.body_schema))

        old_sections = _extract_contract_sections(old.get("description"))
        new_sections = _extract_contract_sections(inc.description)
        if old_sections.get("auth") != new_sections.get("auth"):
            changes.append(
                {
                    "area": "auth",
                    "field": "securitySchemes",
                    "change_type": "modified",
                    "breaking": True,
                    "detail": f"鉴权方式变更: {old_sections.get('auth') or '无'} -> {new_sections.get('auth') or '无'}",
                }
            )
        if old_sections.get("params_constraints") != new_sections.get("params_constraints"):
            changes.append(
                {
                    "area": "contract",
                    "field": "params_constraints",
                    "change_type": "modified",
                    "breaking": True,
                    "detail": "参数必填/类型/范围约束发生变更",
                }
            )
        if old_sections.get("body_constraints") != new_sections.get("body_constraints"):
            changes.append(
                {
                    "area": "contract",
                    "field": "body_constraints",
                    "change_type": "modified",
                    "breaking": True,
                    "detail": "请求体必填/长度/枚举约束发生变更",
                }
            )
        if old_sections.get("responses") != new_sections.get("responses"):
            changes.append(
                {
                    "area": "responses",
                    "field": "responses",
                    "change_type": "modified",
                    "breaking": True,
                    "detail": "预期响应状态码或返回字段结构发生变更",
                }
            )
        if not changes and (old.get("name") or "") != inc.name:
            changes.append(
                {
                    "area": "meta",
                    "field": "name",
                    "change_type": "modified",
                    "breaking": False,
                    "detail": f"接口名称变更: {old.get('name')} -> {inc.name}",
                }
            )

        if not changes:
            unchanged_count += 1
            continue

        ep_id = int(old["id"])
        impacted = cases_map.get(ep_id, [])
        for c in impacted:
            impacted_case_ids.add(int(c["case_id"]))

        modified.append(
            {
                "endpoint_id": ep_id,
                "name": inc.name,
                "method": inc.method,
                "path": inc.path,
                "breaking": any(ch["breaking"] for ch in changes),
                "changes": changes,
                "impacted_cases": impacted,
            }
        )

    # 2. 文档中已消失的存量接口（可能废弃或路径改名）
    for key, old in existing_by_key.items():
        if key in incoming_by_key:
            continue
        ep_id = int(old["id"])
        impacted = cases_map.get(ep_id, [])
        for c in impacted:
            impacted_case_ids.add(int(c["case_id"]))
        removed.append(
            {
                "endpoint_id": ep_id,
                "name": str(old.get("name") or ""),
                "method": str(old["method"]).upper(),
                "path": str(old["path"]),
                "impacted_cases": impacted,
            }
        )

    breaking_count = sum(1 for item in modified if item["breaking"]) + len(removed)
    return {
        "summary": {
            "added_count": len(added),
            "modified_count": len(modified),
            "breaking_count": breaking_count,
            "removed_count": len(removed),
            "unchanged_count": unchanged_count,
            "impacted_case_count": len(impacted_case_ids),
        },
        "added": added,
        "modified": modified,
        "removed": removed,
    }
