from typing import Any

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.security import SSRFBlockedError, validate_outbound_url
from app.engine.context import VAR_PATTERN
from app.engine.curl_parser import parse_curl_command
from app.engine.extractor import extract_variables
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.project import Project
from app.models.suite import SuiteCase
from app.models.test_case import TestCase
from app.schemas.ai import (
    AIConfigRead,
    AIGenerateCasesRequest,
    AIGenerateCasesResponse,
    EndpointProbeRequest,
    EndpointProbeResponse,
)
from app.schemas.endpoint import (
    CurlImportRequest,
    CurlImportResponse,
    EndpointBatchDelete,
    EndpointBatchDeleteResponse,
    EndpointCreate,
    EndpointRead,
    EndpointUpdate,
    SwaggerDiffResponse,
    SwaggerImportRequest,
    SwaggerImportResponse,
)
from app.schemas.test_case import TestCaseCreate
from app.services.ai_service import (
    AIConfigError,
    AIServiceError,
    generate_test_cases,
    get_batch_relay_vars,
    get_safe_ai_config,
    probe_endpoint_raw_and_sample,
    probe_endpoint_sample,
    update_batch_relay_vars,
)
from app.services.swagger_diff import compute_endpoint_diff
from app.services.swagger_parser import (
    ParsedEndpoint,
    extract_document_description,
    load_spec_from_text,
    parse_api_document,
)

router = APIRouter(tags=["Endpoints"])


def _ensure_project_exists(project_id: int, db: Session) -> None:
    if not db.get(Project, project_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )


def _serialize_endpoint(ep: ApiEndpoint, case_count: int = 0) -> EndpointRead:
    return EndpointRead(
        id=ep.id,
        project_id=ep.project_id,
        name=ep.name,
        method=ep.method,
        path=ep.path,
        headers_schema=ep.headers_schema or {},
        params_schema=ep.params_schema or {},
        body_schema=ep.body_schema if ep.body_schema is not None else {},
        tags=list(ep.tags or []),
        description=ep.description,
        case_count=case_count,
    )


@router.get(
    "/api/projects/{project_id}/endpoints",
    response_model=list[EndpointRead],
    summary="获取项目下的接口列表（含分组标签与关联用例数）",
)
def list_endpoints(
    project_id: int,
    db: Session = Depends(get_db),
) -> list[EndpointRead]:
    _ensure_project_exists(project_id, db)
    stmt = (
        select(ApiEndpoint)
        .where(ApiEndpoint.project_id == project_id)
        .order_by(ApiEndpoint.id.asc())
    )
    endpoints = list(db.execute(stmt).scalars().all())
    counts_rows = db.execute(
        select(TestCase.endpoint_id, func.count(TestCase.id))
        .where(TestCase.project_id == project_id)
        .group_by(TestCase.endpoint_id)
    ).all()
    counts_map = {int(ep_id): int(cnt) for ep_id, cnt in counts_rows}
    return [_serialize_endpoint(ep, counts_map.get(ep.id, 0)) for ep in endpoints]


@router.post(
    "/api/projects/{project_id}/endpoints",
    response_model=EndpointRead,
    status_code=status.HTTP_201_CREATED,
    summary="手动创建接口定义",
)
def create_endpoint(
    project_id: int,
    payload: EndpointCreate,
    db: Session = Depends(get_db),
) -> EndpointRead:
    _ensure_project_exists(project_id, db)
    endpoint = ApiEndpoint(project_id=project_id, **payload.model_dump())
    db.add(endpoint)
    db.commit()
    db.refresh(endpoint)
    return _serialize_endpoint(endpoint, 0)


@router.post(
    "/api/projects/{project_id}/endpoints/import-curl",
    response_model=CurlImportResponse,
    status_code=status.HTTP_201_CREATED,
    summary="粘贴 cURL 命令一键导入接口定义并可选生成可直接执行的测试用例",
)
def import_curl_endpoint(
    project_id: int,
    payload: CurlImportRequest,
    db: Session = Depends(get_db),
) -> CurlImportResponse:
    _ensure_project_exists(project_id, db)
    try:
        parsed = parse_curl_command(payload.curl_command)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    tags = []
    for t in payload.tags or ["cURL"]:
        cleaned = str(t or "").strip()
        if cleaned and cleaned not in tags:
            tags.append(cleaned)

    ep_name = (payload.name or "").strip() or parsed.suggested_name
    existing = db.execute(
        select(ApiEndpoint).where(
            ApiEndpoint.project_id == project_id,
            ApiEndpoint.method == parsed.method,
            ApiEndpoint.path == parsed.path,
        )
    ).scalars().first()

    created_endpoint = False
    if existing:
        if payload.overwrite:
            existing.name = ep_name
            existing.headers_schema = parsed.headers
            existing.params_schema = parsed.params
            existing.body_schema = parsed.body if parsed.body is not None else {}
            existing.tags = tags
        endpoint = existing
    else:
        endpoint = ApiEndpoint(
            project_id=project_id,
            name=ep_name,
            method=parsed.method,
            path=parsed.path,
            headers_schema=parsed.headers,
            params_schema=parsed.params,
            body_schema=parsed.body if parsed.body is not None else {},
            tags=tags,
            description=f"从 cURL 导入（源地址：{parsed.base_url or '相对路径'}，Body 类型：{parsed.body_type}）",
        )
        db.add(endpoint)
        created_endpoint = True
    db.flush()

    created_case_id: int | None = None
    if payload.create_case:
        max_order = (
            db.execute(
                select(func.max(TestCase.order_index)).where(TestCase.project_id == project_id)
            ).scalar()
            or 0
        )
        case = TestCase(
            project_id=project_id,
            endpoint_id=endpoint.id,
            name=f"{ep_name} (cURL)"[:150],
            category="functional",
            order_index=int(max_order) + 10,
            enabled=True,
            body_type=parsed.body_type,
            request_headers=parsed.headers,
            request_params=parsed.params,
            request_body=parsed.body if parsed.body is not None else {},
            extractors=[],
            assertions=[{"type": "status_code", "operator": "eq", "expected": 200}],
            is_ai_generated=False,
        )
        db.add(case)
        db.flush()
        created_case_id = case.id

    db.commit()
    db.refresh(endpoint)
    case_count = (
        db.execute(
            select(func.count(TestCase.id)).where(TestCase.endpoint_id == endpoint.id)
        ).scalar()
        or 0
    )

    msg = (
        f"已导入接口 [{endpoint.method}] {endpoint.path}"
        + (f" 并生成用例 #{created_case_id}" if created_case_id else "")
    )
    return CurlImportResponse(
        endpoint=_serialize_endpoint(endpoint, int(case_count)),
        created_endpoint=created_endpoint,
        created_case_id=created_case_id,
        detected_base_url=parsed.base_url or None,
        detected_body_type=parsed.body_type,
        message=msg,
    )


def _load_and_parse_swagger_payload(
    payload: SwaggerImportRequest,
) -> tuple[dict, list[ParsedEndpoint], str]:
    """统一加载并解析 OpenAPI / Swagger / Postman 文档（供导入与变更 Diff 复用）。"""
    spec_data = payload.spec
    if spec_data is None and payload.raw_content:
        try:
            spec_data = load_spec_from_text(payload.raw_content)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
    elif spec_data is None and payload.spec_url:
        try:
            safe_url = validate_outbound_url(
                payload.spec_url,
                block_cloud_metadata=settings.ssrf_block_cloud_metadata,
                block_private_ips=settings.ssrf_block_private_ips,
                allowed_hosts=settings.ssrf_allowed_hosts,
            )
        except SSRFBlockedError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"SSRF 安全拦截：{exc}",
            ) from exc

        try:
            resp = httpx.get(safe_url, timeout=10.0, follow_redirects=False)
            resp.raise_for_status()
            spec_data = load_spec_from_text(resp.text)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Failed to fetch or parse API document from '{payload.spec_url}': {exc}",
            ) from exc

    try:
        parsed_endpoints, detected_format = parse_api_document(
            spec_data or {},
            path_prefix=payload.path_prefix,
            convert_path_params=payload.convert_path_params,
            include_server_base_path=payload.include_server_base_path,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return spec_data or {}, parsed_endpoints, detected_format


@router.post(
    "/api/projects/{project_id}/endpoints/diff-swagger",
    response_model=SwaggerDiffResponse,
    summary="预览 OpenAPI / Swagger / Postman 文档变更 Diff 及受影响存量用例（不写入数据库）",
)
def diff_swagger_endpoints(
    project_id: int,
    payload: SwaggerImportRequest,
    db: Session = Depends(get_db),
) -> SwaggerDiffResponse:
    _ensure_project_exists(project_id, db)
    _, parsed_endpoints, detected_format = _load_and_parse_swagger_payload(payload)

    existing_rows = list(
        db.execute(select(ApiEndpoint).where(ApiEndpoint.project_id == project_id))
        .scalars()
        .all()
    )
    existing_dicts = [
        {
            "id": ep.id,
            "name": ep.name,
            "method": ep.method,
            "path": ep.path,
            "headers_schema": ep.headers_schema or {},
            "params_schema": ep.params_schema or {},
            "body_schema": ep.body_schema or {},
            "description": ep.description,
        }
        for ep in existing_rows
    ]

    case_rows = list(
        db.execute(
            select(TestCase)
            .where(TestCase.project_id == project_id)
            .order_by(TestCase.order_index.asc(), TestCase.id.asc())
        )
        .scalars()
        .all()
    )
    cases_by_ep: dict[int, list[dict]] = {}
    for tc in case_rows:
        cases_by_ep.setdefault(tc.endpoint_id, []).append(
            {
                "case_id": tc.id,
                "case_name": tc.name,
                "category": tc.category,
            }
        )

    diff_data = compute_endpoint_diff(
        existing_endpoints=existing_dicts,
        incoming_endpoints=parsed_endpoints,
        cases_by_endpoint_id=cases_by_ep,
    )
    return SwaggerDiffResponse(detected_format=detected_format, **diff_data)


@router.post(
    "/api/projects/{project_id}/endpoints/import-swagger",
    response_model=SwaggerImportResponse,
    summary="解析 OpenAPI 3.x / Swagger 2.0（JSON/YAML）或 Postman Collection 并批量导入接口",
)
def import_swagger_endpoints(
    project_id: int,
    payload: SwaggerImportRequest,
    db: Session = Depends(get_db),
) -> SwaggerImportResponse:
    _ensure_project_exists(project_id, db)
    spec_data, parsed_endpoints, detected_format = _load_and_parse_swagger_payload(payload)

    # 若文档带全局说明且当前项目描述为空，自动回填为项目级 AI 规范
    project_description_synced = False
    if payload.sync_project_description:
        doc_desc = extract_document_description(spec_data or {})
        project = db.get(Project, project_id)
        if doc_desc and project and not (project.description or "").strip():
            project.description = doc_desc
            project_description_synced = True

    # 一次性查出项目下已有接口，按 (method, path) 做幂等去重
    existing_rows = db.execute(
        select(ApiEndpoint).where(ApiEndpoint.project_id == project_id)
    ).scalars().all()
    existing_map = {(ep.method.upper(), ep.path): ep for ep in existing_rows}

    created_count = 0
    updated_count = 0
    skipped_count = 0
    affected: list[ApiEndpoint] = []

    for item in parsed_endpoints:
        key = (item.method, item.path)
        existing = existing_map.get(key)
        if existing:
            if payload.overwrite:
                existing.name = item.name
                existing.headers_schema = item.headers_schema
                existing.params_schema = item.params_schema
                existing.body_schema = item.body_schema
                existing.tags = list(item.tags or [])
                existing.description = item.description
                updated_count += 1
                affected.append(existing)
            else:
                skipped_count += 1
            continue

        new_ep = ApiEndpoint(
            project_id=project_id,
            name=item.name,
            method=item.method,
            path=item.path,
            headers_schema=item.headers_schema,
            params_schema=item.params_schema,
            body_schema=item.body_schema,
            tags=list(item.tags or []),
            description=item.description,
        )
        db.add(new_ep)
        existing_map[key] = new_ep
        created_count += 1
        affected.append(new_ep)

    db.commit()
    for ep in affected:
        db.refresh(ep)

    return SwaggerImportResponse(
        detected_format=detected_format,
        project_description_synced=project_description_synced,
        created_count=created_count,
        updated_count=updated_count,
        skipped_count=skipped_count,
        endpoints=[_serialize_endpoint(ep) for ep in affected],
    )


def _cascade_delete_endpoints(endpoint_ids: list[int], db: Session) -> tuple[int, int]:
    """在单事务中删除接口并显式级联清理关联用例及套件绑定（兼容未开外键级联的 SQLite）。"""
    unique_ids = list(dict.fromkeys(endpoint_ids))
    rows = list(
        db.execute(select(ApiEndpoint).where(ApiEndpoint.id.in_(unique_ids))).scalars().all()
    )
    if not rows:
        return 0, 0

    found_ep_ids = [row.id for row in rows]
    related_cases = list(
        db.execute(select(TestCase).where(TestCase.endpoint_id.in_(found_ep_ids))).scalars().all()
    )
    related_case_ids = [tc.id for tc in related_cases]

    if related_case_ids:
        db.execute(delete(SuiteCase).where(SuiteCase.case_id.in_(related_case_ids)))
        for tc in related_cases:
            db.delete(tc)

    for row in rows:
        db.delete(row)

    db.commit()
    return len(rows), len(related_cases)


@router.post(
    "/api/endpoints/batch-delete",
    response_model=EndpointBatchDeleteResponse,
    summary="批量删除选中的接口定义（同步级联清理关联测试用例）",
)
def batch_delete_endpoints(
    payload: EndpointBatchDelete,
    db: Session = Depends(get_db),
) -> EndpointBatchDeleteResponse:
    deleted_count, deleted_cases_count = _cascade_delete_endpoints(payload.endpoint_ids, db)
    return EndpointBatchDeleteResponse(
        deleted_count=deleted_count,
        deleted_cases_count=deleted_cases_count,
    )


@router.get(
    "/api/endpoints/{endpoint_id}",
    response_model=EndpointRead,
    summary="获取接口详情",
)
def get_endpoint(endpoint_id: int, db: Session = Depends(get_db)) -> EndpointRead:
    endpoint = db.get(ApiEndpoint, endpoint_id)
    if not endpoint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Endpoint not found")
    cnt = (
        db.execute(select(func.count(TestCase.id)).where(TestCase.endpoint_id == endpoint.id)).scalar()
        or 0
    )
    return _serialize_endpoint(endpoint, int(cnt))


@router.put(
    "/api/endpoints/{endpoint_id}",
    response_model=EndpointRead,
    summary="更新接口定义",
)
def update_endpoint(
    endpoint_id: int,
    payload: EndpointUpdate,
    db: Session = Depends(get_db),
) -> EndpointRead:
    endpoint = db.get(ApiEndpoint, endpoint_id)
    if not endpoint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Endpoint not found")

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(endpoint, field, value)

    db.commit()
    db.refresh(endpoint)
    cnt = (
        db.execute(select(func.count(TestCase.id)).where(TestCase.endpoint_id == endpoint.id)).scalar()
        or 0
    )
    return _serialize_endpoint(endpoint, int(cnt))


@router.delete(
    "/api/endpoints/{endpoint_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除接口定义（同步级联清理关联测试用例）",
)
def delete_endpoint(endpoint_id: int, db: Session = Depends(get_db)) -> Response:
    endpoint = db.get(ApiEndpoint, endpoint_id)
    if not endpoint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Endpoint not found")

    _cascade_delete_endpoints([endpoint.id], db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/api/ai/config",
    response_model=AIConfigRead,
    tags=["AI"],
    summary="查看当前生效的大模型接入点、动态拉取的可用模型清单与脱敏 Key 状态",
)
def read_ai_config(
    refresh: bool = Query(
        default=False,
        description="是否跳过 5 分钟内存缓存，强制从 LLM_BASE_URL/models 重新拉取模型列表",
    ),
) -> AIConfigRead:
    return AIConfigRead(**get_safe_ai_config(refresh=refresh))


@router.post(
    "/api/endpoints/{endpoint_id}/probe",
    response_model=EndpointProbeResponse,
    tags=["AI"],
    summary="手动试跑单次接口并采样真实响应，供确认后喂给 AI 生成精准断言",
)
def probe_endpoint_for_ai(
    endpoint_id: int,
    payload: EndpointProbeRequest,
    db: Session = Depends(get_db),
) -> EndpointProbeResponse:
    endpoint = db.get(ApiEndpoint, endpoint_id)
    if not endpoint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Endpoint not found")

    env = db.get(Environment, payload.env_id)
    if not env or env.project_id != endpoint.project_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Environment {payload.env_id} does not belong to project {endpoint.project_id}",
        )
    try:
        validate_outbound_url(
            env.base_url,
            block_cloud_metadata=settings.ssrf_block_cloud_metadata,
            block_private_ips=settings.ssrf_block_private_ips,
            allowed_hosts=settings.ssrf_allowed_hosts,
        )
    except SSRFBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"SSRF 安全拦截：{exc}",
        ) from exc

    endpoint_info = {
        "name": endpoint.name,
        "method": endpoint.method,
        "path": endpoint.path,
        "headers_schema": endpoint.headers_schema,
        "params_schema": endpoint.params_schema,
        "body_schema": endpoint.body_schema,
        "description": endpoint.description,
    }
    sample = probe_endpoint_sample(
        base_url=env.base_url,
        endpoint_info=endpoint_info,
        env_vars=env.variables or {},
        override_headers=payload.headers,
        override_params=payload.params,
        override_body=payload.body,
        timeout=float(env.timeout_seconds or 10.0),
        verify_ssl=bool(env.verify_ssl),
        default_headers=env.default_headers or {},
    )
    return EndpointProbeResponse(**sample)


_LOGIN_PATH_HINTS = ("/login", "/signin", "/sign-in", "/oauth/token", "/auth/token")
_DESTRUCTIVE_PATH_HINTS = ("/logout", "/signout", "/sign-out", "/revoke")


def _is_login_endpoint(path: str) -> bool:
    lower = (path or "").strip().lower()
    return any(hint in lower for hint in _LOGIN_PATH_HINTS)


def _is_destructive_probe_endpoint(method: str, path: str) -> bool:
    if (method or "").upper() == "DELETE":
        return True
    lower = (path or "").strip().lower()
    return any(hint in lower for hint in _DESTRUCTIVE_PATH_HINTS)


def _collect_vars_from_value(value: Any, found: set[str]) -> None:
    if isinstance(value, str):
        for match in VAR_PATTERN.finditer(value):
            name = match.group(1)
            if not name.startswith("$") and not name.startswith("_req_"):
                found.add(name)
    elif isinstance(value, dict):
        for k, v in value.items():
            _collect_vars_from_value(k, found)
            _collect_vars_from_value(v, found)
    elif isinstance(value, list):
        for item in value:
            _collect_vars_from_value(item, found)


def _collect_project_required_vars(project_endpoints: list[ApiEndpoint]) -> list[str]:
    required: set[str] = set()
    for ep in project_endpoints:
        _collect_vars_from_value(ep.path or "", required)
        _collect_vars_from_value(ep.headers_schema or {}, required)
        _collect_vars_from_value(ep.params_schema or {}, required)
        _collect_vars_from_value(ep.body_schema or {}, required)
        # 刷新 Token 类接口即使文档示例未写成 {{refresh_token}}，也提示登录接口提取 refresh_token
        if "refresh" in (ep.path or "").lower() and isinstance(ep.body_schema, dict):
            if "refresh_token" in ep.body_schema:
                required.add("refresh_token")
    return sorted(required)


@router.post(
    "/api/endpoints/{endpoint_id}/ai-generate-cases",
    response_model=AIGenerateCasesResponse,
    summary="AI 智能生成结构化预览用例（支持白盒链式接力试跑与跨接口契约对齐，不直接落库）",
)
def ai_generate_cases_for_endpoint(
    endpoint_id: int,
    payload: AIGenerateCasesRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> AIGenerateCasesResponse:
    endpoint = db.get(ApiEndpoint, endpoint_id)
    if not endpoint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Endpoint not found")

    req = payload or AIGenerateCasesRequest()
    endpoint_info = {
        "name": endpoint.name,
        "method": endpoint.method,
        "path": endpoint.path,
        "headers_schema": endpoint.headers_schema,
        "params_schema": endpoint.params_schema,
        "body_schema": endpoint.body_schema,
        "description": endpoint.description,
    }

    # 自动注入项目级描述作为全项目共享响应/鉴权规范（写一次管全部接口）
    project = db.get(Project, endpoint.project_id)
    project_convention = (project.description or "").strip() if project else None

    # 收集当前项目所有环境已配置的全局变量名（仅传键名，绝不向大模型泄露真实密码值）
    project_envs = list(
        db.execute(
            select(Environment).where(Environment.project_id == endpoint.project_id)
        )
        .scalars()
        .all()
    )
    available_env_vars = sorted(
        {str(k) for env_item in project_envs for k in (env_item.variables or {}).keys()}
    )

    # 收集项目所有接口路径占位符与全项目下游消费变量清单，让 AI 跨接口自动统一变量契约
    project_endpoints = list(
        db.execute(
            select(ApiEndpoint).where(ApiEndpoint.project_id == endpoint.project_id)
        )
        .scalars()
        .all()
    )
    project_path_vars = sorted(
        {
            match.group(1)
            for ep in project_endpoints
            for match in VAR_PATTERN.finditer(ep.path or "")
            if not match.group(1).startswith("$")
        }
    )
    project_required_vars = _collect_project_required_vars(project_endpoints)

    # 聚合项目已有启用用例（其他接口）+ 本批前面刚生成用例产出的变量名，强制下游复用不另起别名
    existing_cases = list(
        db.execute(
            select(TestCase).where(
                TestCase.project_id == endpoint.project_id,
                TestCase.enabled.is_(True),
                TestCase.endpoint_id != endpoint.id,
            )
        )
        .scalars()
        .all()
    )
    produced_var_set: set[str] = set()
    for tc in existing_cases:
        for ext in tc.extractors or []:
            if isinstance(ext, dict) and ext.get("var_name"):
                produced_var_set.add(str(ext["var_name"]).strip())
    for var_name in req.extra_produced_vars or []:
        cleaned = str(var_name or "").strip()
        if cleaned:
            produced_var_set.add(cleaned)
    existing_produced_vars = sorted(produced_var_set)

    # 优先复用前端手动试跑已确认的响应样本；否则按 probe_env_id + batch_session_id 执行白盒接力试跑
    probe_summary = req.probe_sample
    raw_probe_resp: dict[str, Any] | None = None
    if probe_summary is None and req.probe_env_id is not None:
        env = db.get(Environment, req.probe_env_id)
        if not env or env.project_id != endpoint.project_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Environment {req.probe_env_id} does not belong to project {endpoint.project_id}",
            )
        try:
            validate_outbound_url(
                env.base_url,
                block_cloud_metadata=settings.ssrf_block_cloud_metadata,
                block_private_ips=settings.ssrf_block_private_ips,
                allowed_hosts=settings.ssrf_allowed_hosts,
            )
        except SSRFBlockedError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"SSRF 安全拦截：{exc}",
            ) from exc

        if (
            req.auto_probe
            and req.skip_destructive_probe
            and _is_destructive_probe_endpoint(endpoint.method, endpoint.path)
        ):
            probe_summary = {
                "ok": False,
                "skipped": True,
                "request_url": endpoint.path,
                "error": "已按安全策略跳过 DELETE / 登出类接口的自动试跑",
            }
        else:
            merged_probe_vars = dict(env.variables or {})
            if req.batch_session_id:
                merged_probe_vars.update(get_batch_relay_vars(req.batch_session_id))
            is_non_login_post = (
                endpoint.method.upper() == "POST" and not _is_login_endpoint(endpoint.path)
            )
            probe_summary, raw_probe_resp = probe_endpoint_raw_and_sample(
                base_url=env.base_url,
                endpoint_info=endpoint_info,
                env_vars=merged_probe_vars,
                extra_headers=req.probe_headers or None,
                timeout=float(env.timeout_seconds or 10.0),
                verify_ssl=bool(env.verify_ssl),
                default_headers=env.default_headers or {},
                auto_unique_fields=is_non_login_post,
                auto_bind_context_fields=True,
            )

    extractor_warnings: list[str] = []
    try:
        validated_list, attempts, model_name = generate_test_cases(
            endpoint_info=endpoint_info,
            count=req.count,
            extra_requirement=req.extra_requirement,
            project_convention=project_convention or None,
            available_env_vars=available_env_vars or None,
            project_path_vars=project_path_vars or None,
            project_required_vars=project_required_vars or None,
            existing_produced_vars=existing_produced_vars or None,
            live_probe_sample=probe_summary,
            raw_probe_response=raw_probe_resp,
            extractor_warnings_out=extractor_warnings,
            model=req.model.strip() if req.model else None,
        )
    except AIConfigError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except AIServiceError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    # 若启用了批量白盒接力会话且探针拿到 2xx，用正向用例提取规则将真实变量写入服务端内存会话供下游接口接力
    extracted_relay_var_names: list[str] = []
    if (
        req.batch_session_id
        and isinstance(raw_probe_resp, dict)
        and isinstance(raw_probe_resp.get("status_code"), int)
        and 200 <= raw_probe_resp["status_code"] < 300
    ):
        relay_vars: dict[str, Any] = {}
        for item in validated_list.cases:
            if item.category != "functional" or not item.extractors:
                continue
            extracted = extract_variables(
                raw_probe_resp,
                [ext.model_dump() for ext in item.extractors],
            )
            relay_vars.update(extracted)
        if relay_vars:
            extracted_relay_var_names = update_batch_relay_vars(
                req.batch_session_id,
                relay_vars,
            )

    # 仅组装预览对象（附带 project_id / endpoint_id / path_params / is_ai_generated=True），严禁直接入库
    preview_cases = [
        TestCaseCreate(
            project_id=endpoint.project_id,
            endpoint_id=endpoint.id,
            name=item.name,
            category=item.category,
            order_index=item.order_index,
            request_headers=item.request_headers,
            path_params=item.path_params,
            request_params=item.request_params,
            request_body=item.request_body,
            extractors=item.extractors,
            assertions=item.assertions,
            is_ai_generated=True,
        )
        for item in validated_list.cases
    ]

    return AIGenerateCasesResponse(
        endpoint_id=endpoint.id,
        project_id=endpoint.project_id,
        model=model_name,
        attempts=attempts,
        probe_summary=probe_summary,
        batch_session_id=req.batch_session_id,
        extracted_relay_var_names=extracted_relay_var_names,
        extractor_warnings=extractor_warnings,
        cases=preview_cases,
    )
