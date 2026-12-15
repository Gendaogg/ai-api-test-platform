import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.security import SSRFBlockedError, validate_outbound_url
from app.engine.context import VAR_PATTERN
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.project import Project
from app.models.test_case import TestCase
from app.schemas.ai import (
    AIConfigRead,
    AIGenerateCasesRequest,
    AIGenerateCasesResponse,
    EndpointProbeRequest,
    EndpointProbeResponse,
)
from app.schemas.endpoint import (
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
    get_safe_ai_config,
    probe_endpoint_sample,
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


@router.get(
    "/api/projects/{project_id}/endpoints",
    response_model=list[EndpointRead],
    summary="获取项目下的接口列表",
)
def list_endpoints(
    project_id: int,
    db: Session = Depends(get_db),
) -> list[ApiEndpoint]:
    _ensure_project_exists(project_id, db)
    stmt = (
        select(ApiEndpoint)
        .where(ApiEndpoint.project_id == project_id)
        .order_by(ApiEndpoint.id.asc())
    )
    return list(db.execute(stmt).scalars().all())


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
) -> ApiEndpoint:
    _ensure_project_exists(project_id, db)
    endpoint = ApiEndpoint(project_id=project_id, **payload.model_dump())
    db.add(endpoint)
    db.commit()
    db.refresh(endpoint)
    return endpoint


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
        endpoints=[EndpointRead.model_validate(ep) for ep in affected],
    )


@router.get(
    "/api/endpoints/{endpoint_id}",
    response_model=EndpointRead,
    summary="获取接口详情",
)
def get_endpoint(endpoint_id: int, db: Session = Depends(get_db)) -> ApiEndpoint:
    endpoint = db.get(ApiEndpoint, endpoint_id)
    if not endpoint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Endpoint not found")
    return endpoint


@router.put(
    "/api/endpoints/{endpoint_id}",
    response_model=EndpointRead,
    summary="更新接口定义",
)
def update_endpoint(
    endpoint_id: int,
    payload: EndpointUpdate,
    db: Session = Depends(get_db),
) -> ApiEndpoint:
    endpoint = db.get(ApiEndpoint, endpoint_id)
    if not endpoint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Endpoint not found")

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(endpoint, field, value)

    db.commit()
    db.refresh(endpoint)
    return endpoint


@router.delete(
    "/api/endpoints/{endpoint_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除接口定义",
)
def delete_endpoint(endpoint_id: int, db: Session = Depends(get_db)) -> Response:
    endpoint = db.get(ApiEndpoint, endpoint_id)
    if not endpoint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Endpoint not found")

    db.delete(endpoint)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/api/ai/config",
    response_model=AIConfigRead,
    tags=["AI"],
    summary="查看当前生效的大模型接入点、默认模型与脱敏 Key 状态",
)
def read_ai_config() -> AIConfigRead:
    return AIConfigRead(**get_safe_ai_config())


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
    )
    return EndpointProbeResponse(**sample)


@router.post(
    "/api/endpoints/{endpoint_id}/ai-generate-cases",
    response_model=AIGenerateCasesResponse,
    summary="AI 智能生成结构化预览用例（不直接落库，供人工勾选后批量保存）",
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

    # 收集项目所有接口路径里的 {{var}} 占位符（如 oid、uid），让 AI 提取变量时自动统一命名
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
        }
    )

    # 优先复用前端手动试跑已确认的响应样本，避免重复发请求；否则按 probe_env_id 自动试探
    probe_summary = req.probe_sample
    if probe_summary is None and req.probe_env_id is not None:
        env = db.get(Environment, req.probe_env_id)
        if not env or env.project_id != endpoint.project_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Environment {req.probe_env_id} does not belong to project {endpoint.project_id}",
            )
        probe_summary = probe_endpoint_sample(
            base_url=env.base_url,
            endpoint_info=endpoint_info,
            env_vars=env.variables or {},
            extra_headers=req.probe_headers or None,
        )

    try:
        validated_list, attempts, model_name = generate_test_cases(
            endpoint_info=endpoint_info,
            count=req.count,
            extra_requirement=req.extra_requirement,
            project_convention=project_convention or None,
            available_env_vars=available_env_vars or None,
            project_path_vars=project_path_vars or None,
            live_probe_sample=probe_summary,
            model=req.model.strip() if req.model else None,
        )
    except AIConfigError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except AIServiceError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    # 仅组装预览对象（附带 project_id / endpoint_id / is_ai_generated=True），严禁直接入库
    preview_cases = [
        TestCaseCreate(
            project_id=endpoint.project_id,
            endpoint_id=endpoint.id,
            name=item.name,
            category=item.category,
            order_index=item.order_index,
            request_headers=item.request_headers,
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
        cases=preview_cases,
    )
