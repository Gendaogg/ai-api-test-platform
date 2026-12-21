from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.engine.functions import BUILTIN_FUNCTIONS
from app.engine.lineage import CaseLineageInput, analyze_case_lineage
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.project import Project
from app.models.suite import SuiteCase, TestSuite
from app.models.test_case import TestCase
from app.schemas.test_case import (
    ApplyTopologicalOrderRequest,
    ApplyTopologicalOrderResponse,
    CaseDebugRequest,
    CaseDebugResponse,
    LineageReportRead,
    PreviewLineageRequest,
    TestCaseBatchCreate,
    TestCaseBatchDelete,
    TestCaseBatchDeleteResponse,
    TestCaseCreate,
    TestCaseRead,
    TestCaseUpdate,
)
from app.services.runner_service import execute_case_debug_sync

router = APIRouter(tags=["Test Cases"])


def _validate_case_refs(project_id: int, endpoint_id: int, db: Session) -> None:
    """校验项目和接口均存在，且接口确实归属于该项目。"""
    if not db.get(Project, project_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )
    endpoint = db.get(ApiEndpoint, endpoint_id)
    if not endpoint or endpoint.project_id != project_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Endpoint {endpoint_id} does not belong to project {project_id}",
        )


@router.get(
    "/api/projects/{project_id}/cases",
    response_model=list[TestCaseRead],
    summary="按执行顺序查询项目下的测试用例",
)
def list_cases(
    project_id: int,
    endpoint_id: int | None = Query(default=None, description="按接口 ID 过滤"),
    category: str | None = Query(default=None, description="按分类过滤：functional/boundary/security"),
    db: Session = Depends(get_db),
) -> list[TestCase]:
    if not db.get(Project, project_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )

    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if endpoint_id is not None:
        stmt = stmt.where(TestCase.endpoint_id == endpoint_id)
    if category is not None:
        stmt = stmt.where(TestCase.category == category)

    # 严格按 order_index ASC, id ASC 排序，保证前置登录等依赖顺序清晰可见
    stmt = stmt.order_by(TestCase.order_index.asc(), TestCase.id.asc())
    return list(db.execute(stmt).scalars().all())


def _build_lineage_context(
    project_id: int,
    env_id: int | None,
    suite_id: int | None,
    db: Session,
) -> tuple[list[CaseLineageInput], set[str], list[SuiteCase] | None]:
    if not db.get(Project, project_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )

    env_var_names: set[str] = set()
    if env_id is not None:
        env = db.get(Environment, env_id)
        if not env or env.project_id != project_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Environment {env_id} not found in project {project_id}",
            )
        env_var_names.update(str(k) for k in (env.variables or {}).keys())
    else:
        envs = list(
            db.execute(select(Environment).where(Environment.project_id == project_id))
            .scalars()
            .all()
        )
        for env_item in envs:
            env_var_names.update(str(k) for k in (env_item.variables or {}).keys())

    suite_links: list[SuiteCase] | None = None
    ordered_pairs: list[tuple[TestCase, int]] = []

    if suite_id is not None:
        suite = db.get(TestSuite, suite_id)
        if not suite or suite.project_id != project_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"TestSuite {suite_id} not found in project {project_id}",
            )
        env_var_names.update(str(k) for k in (suite.variables or {}).keys())
        suite_links = list(
            db.execute(
                select(SuiteCase)
                .where(SuiteCase.suite_id == suite_id)
                .order_by(SuiteCase.order_index.asc(), SuiteCase.id.asc())
            )
            .scalars()
            .all()
        )
        case_ids = {link.case_id for link in suite_links}
        cases_by_id = (
            {
                c.id: c
                for c in db.execute(select(TestCase).where(TestCase.id.in_(case_ids)))
                .scalars()
                .all()
            }
            if case_ids
            else {}
        )
        for link in suite_links:
            tc = cases_by_id.get(link.case_id)
            if tc:
                ordered_pairs.append((tc, link.order_index))
    else:
        cases = list(
            db.execute(
                select(TestCase)
                .where(TestCase.project_id == project_id, TestCase.enabled.is_(True))
                .order_by(TestCase.order_index.asc(), TestCase.id.asc())
            )
            .scalars()
            .all()
        )
        ordered_pairs = [(c, c.order_index) for c in cases]

    ep_ids = {tc.endpoint_id for tc, _ in ordered_pairs}
    endpoints_by_id = (
        {
            ep.id: ep
            for ep in db.execute(select(ApiEndpoint).where(ApiEndpoint.id.in_(ep_ids)))
            .scalars()
            .all()
        }
        if ep_ids
        else {}
    )

    inputs = [
        CaseLineageInput(
            case_id=tc.id,
            case_name=tc.name,
            order_index=ord_idx,
            path=endpoints_by_id[tc.endpoint_id].path if tc.endpoint_id in endpoints_by_id else "",
            path_params=tc.path_params or {},
            headers=tc.request_headers or {},
            params=tc.request_params or {},
            body=tc.request_body if tc.request_body is not None else {},
            extractors=tc.extractors or [],
            assertions=tc.assertions or [],
        )
        for tc, ord_idx in ordered_pairs
    ]
    return inputs, env_var_names, suite_links


@router.get(
    "/api/projects/{project_id}/cases/lineage",
    response_model=LineageReportRead,
    summary="静态分析变量生产-消费血缘图谱、检测断链与乱序并生成拓扑排序建议",
)
def get_cases_lineage(
    project_id: int,
    env_id: int | None = Query(default=None, description="可选环境 ID"),
    suite_id: int | None = Query(default=None, description="可选套件 ID"),
    db: Session = Depends(get_db),
) -> LineageReportRead:
    inputs, env_var_names, _ = _build_lineage_context(project_id, env_id, suite_id, db)
    report = analyze_case_lineage(inputs, env_var_names=env_var_names)
    return LineageReportRead(**report)


@router.post(
    "/api/projects/{project_id}/cases/preview-lineage",
    response_model=LineageReportRead,
    summary="对未入库的 AI 批量预览用例执行静态变量血缘预检（不写入数据库）",
)
def preview_cases_lineage(
    project_id: int,
    payload: PreviewLineageRequest,
    db: Session = Depends(get_db),
) -> LineageReportRead:
    if not db.get(Project, project_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )

    env_var_names: set[str] = set()
    if payload.env_id is not None:
        env = db.get(Environment, payload.env_id)
        if not env or env.project_id != project_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Environment {payload.env_id} not found in project {project_id}",
            )
        env_var_names.update(str(k) for k in (env.variables or {}).keys())
    else:
        envs = list(
            db.execute(select(Environment).where(Environment.project_id == project_id))
            .scalars()
            .all()
        )
        for env_item in envs:
            env_var_names.update(str(k) for k in (env_item.variables or {}).keys())

    if payload.include_existing_cases:
        existing_cases = list(
            db.execute(
                select(TestCase).where(
                    TestCase.project_id == project_id,
                    TestCase.enabled.is_(True),
                )
            )
            .scalars()
            .all()
        )
        for tc in existing_cases:
            for ext in tc.extractors or []:
                if isinstance(ext, dict) and ext.get("var_name"):
                    env_var_names.add(str(ext["var_name"]).strip())

    ep_ids = {item.endpoint_id for item in payload.cases}
    endpoints_by_id = (
        {
            ep.id: ep
            for ep in db.execute(
                select(ApiEndpoint).where(
                    ApiEndpoint.project_id == project_id,
                    ApiEndpoint.id.in_(ep_ids),
                )
            )
            .scalars()
            .all()
        }
        if ep_ids
        else {}
    )

    inputs = [
        CaseLineageInput(
            case_id=item.temp_id,
            case_name=item.name,
            order_index=item.order_index,
            path=endpoints_by_id[item.endpoint_id].path if item.endpoint_id in endpoints_by_id else "",
            path_params=item.path_params or {},
            headers=item.request_headers or {},
            params=item.request_params or {},
            body=item.request_body if item.request_body is not None else {},
            extractors=item.extractors or [],
            assertions=item.assertions or [],
        )
        for item in payload.cases
    ]
    report = analyze_case_lineage(inputs, env_var_names=env_var_names)
    return LineageReportRead(**report)


@router.post(
    "/api/projects/{project_id}/cases/apply-topological-order",
    response_model=ApplyTopologicalOrderResponse,
    summary="按变量依赖拓扑排序一键重排用例（或套件）执行顺序",
)
def apply_cases_topological_order(
    project_id: int,
    payload: ApplyTopologicalOrderRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> ApplyTopologicalOrderResponse:
    req = payload or ApplyTopologicalOrderRequest()
    inputs, env_var_names, suite_links = _build_lineage_context(
        project_id, req.env_id, req.suite_id, db
    )
    report = analyze_case_lineage(inputs, env_var_names=env_var_names)
    if report["has_cycle"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="检测到循环变量依赖，请先解除循环后再执行拓扑排序",
        )

    order_map = {
        item["case_id"]: item["suggested_order_index"]
        for item in report["suggested_order"]
    }

    updated_count = 0
    if req.suite_id is not None and suite_links is not None:
        for link in suite_links:
            new_idx = order_map.get(link.case_id)
            if new_idx is not None and link.order_index != new_idx:
                link.order_index = new_idx
                updated_count += 1
    else:
        cases = list(
            db.execute(select(TestCase).where(TestCase.project_id == project_id))
            .scalars()
            .all()
        )
        for tc in cases:
            new_idx = order_map.get(tc.id)
            if new_idx is not None and tc.order_index != new_idx:
                tc.order_index = new_idx
                updated_count += 1

    db.commit()
    return ApplyTopologicalOrderResponse(
        updated_count=updated_count,
        has_cycle=False,
        suggested_order=report["suggested_order"],
    )


@router.post(
    "/api/cases",
    response_model=TestCaseRead,
    status_code=status.HTTP_201_CREATED,
    summary="创建单条测试用例",
)
def create_case(
    payload: TestCaseCreate,
    db: Session = Depends(get_db),
) -> TestCase:
    _validate_case_refs(payload.project_id, payload.endpoint_id, db)
    case = TestCase(**payload.model_dump())
    db.add(case)
    db.commit()
    db.refresh(case)
    return case


@router.post(
    "/api/cases/batch",
    response_model=list[TestCaseRead],
    status_code=status.HTTP_201_CREATED,
    summary="批量保存测试用例（供 AI 预览确认后一键入库）",
)
def batch_create_cases(
    payload: TestCaseBatchCreate,
    db: Session = Depends(get_db),
) -> list[TestCase]:
    project_ids = {item.project_id for item in payload.cases}
    endpoint_ids = {item.endpoint_id for item in payload.cases}

    existing_projects = {
        p.id
        for p in db.execute(select(Project).where(Project.id.in_(project_ids))).scalars().all()
    }
    endpoints_by_id = {
        ep.id: ep
        for ep in db.execute(
            select(ApiEndpoint).where(ApiEndpoint.id.in_(endpoint_ids))
        ).scalars().all()
    }

    for idx, item in enumerate(payload.cases):
        if item.project_id not in existing_projects:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Case[{idx}]: project {item.project_id} not found",
            )
        ep = endpoints_by_id.get(item.endpoint_id)
        if not ep or ep.project_id != item.project_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Case[{idx}]: endpoint {item.endpoint_id} does not belong to project {item.project_id}",
            )

    # 单事务批量写入：要么全部成功，要么全部回滚
    case_objs = [TestCase(**item.model_dump()) for item in payload.cases]
    db.add_all(case_objs)
    db.commit()
    for obj in case_objs:
        db.refresh(obj)
    return case_objs


@router.post(
    "/api/cases/batch-delete",
    response_model=TestCaseBatchDeleteResponse,
    summary="批量删除选中的测试用例",
)
def batch_delete_cases(
    payload: TestCaseBatchDelete,
    db: Session = Depends(get_db),
) -> TestCaseBatchDeleteResponse:
    unique_ids = list(dict.fromkeys(payload.case_ids))
    rows = list(
        db.execute(select(TestCase).where(TestCase.id.in_(unique_ids))).scalars().all()
    )
    for row in rows:
        db.delete(row)
    db.commit()
    return TestCaseBatchDeleteResponse(deleted_count=len(rows))


@router.get("/api/cases/{case_id}", response_model=TestCaseRead, summary="获取单条用例详情")
def get_case(case_id: int, db: Session = Depends(get_db)) -> TestCase:
    case = db.get(TestCase, case_id)
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="TestCase not found")
    return case


@router.put("/api/cases/{case_id}", response_model=TestCaseRead, summary="编辑测试用例")
def update_case(
    case_id: int,
    payload: TestCaseUpdate,
    db: Session = Depends(get_db),
) -> TestCase:
    case = db.get(TestCase, case_id)
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="TestCase not found")

    update_data = payload.model_dump(exclude_unset=True)
    if "endpoint_id" in update_data and update_data["endpoint_id"] is not None:
        endpoint = db.get(ApiEndpoint, update_data["endpoint_id"])
        if not endpoint or endpoint.project_id != case.project_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="New endpoint does not belong to the case's project",
            )

    for field, value in update_data.items():
        setattr(case, field, value)

    db.commit()
    db.refresh(case)
    return case


@router.get(
    "/api/engine/functions",
    summary="获取执行引擎内置动态函数清单与示例语法（供前端用例编辑提示）",
)
def get_builtin_engine_functions() -> list[dict[str, str]]:
    docs: dict[str, tuple[str, str]] = {
        "timestamp": ("{{$timestamp}}", "当前 Unix 秒级时间戳 (int)"),
        "timestamp_ms": ("{{$timestamp_ms}}", "当前 Unix 毫秒时间戳 (int)"),
        "uuid": ("{{$uuid}}", "标准 UUID v4"),
        "uuid_short": ("{{$uuid_short(12)}}", "短十六进制随机串（默认 12 位）"),
        "random_int": ("{{$random_int(1, 9999)}}", "闭区间随机整数 (int)"),
        "random_str": ("{{$random_str(8)}}", "随机小写字母数字串"),
        "random_email": ("{{$random_email}}", "唯一测试邮箱，防注册 409 冲突"),
        "random_phone": ("{{$random_phone}}", "随机 11 位测试手机号"),
        "now": ("{{$now('%Y-%m-%d %H:%M:%S')}}", "格式化当前时间"),
        "md5": ("{{$md5(password)}}", "MD5 十六进制摘要（支持传上下文变量名）"),
        "sha256": ("{{$sha256(password)}}", "SHA-256 十六进制摘要"),
        "base64": ("{{$base64('hello')}}", "UTF-8 Base64 编码"),
        "hmac_sha256": ("{{$hmac_sha256(api_secret, payload)}}", "HMAC-SHA256 签名"),
    }
    return [
        {
            "name": name,
            "syntax": docs.get(name, (f"{{{{${name}}}}}", ""))[0],
            "description": docs.get(name, ("", ""))[1],
        }
        for name in sorted(BUILTIN_FUNCTIONS.keys())
    ]


@router.post(
    "/api/projects/{project_id}/cases/debug",
    response_model=CaseDebugResponse,
    summary="用例编辑区单步/带依赖同步即时试跑（支持未保存草稿，不污染正式历史报告）",
)
def debug_case_endpoint(
    project_id: int,
    payload: CaseDebugRequest,
    db: Session = Depends(get_db),
) -> CaseDebugResponse:
    result = execute_case_debug_sync(
        db=db,
        project_id=project_id,
        env_id=payload.env_id,
        endpoint_id=payload.endpoint_id,
        case_id=payload.case_id,
        name=payload.name,
        body_type=payload.body_type,
        request_headers=payload.request_headers,
        path_params=payload.path_params,
        request_params=payload.request_params,
        request_body=payload.request_body,
        extractors=[ext.model_dump() for ext in payload.extractors],
        assertions=[rule.model_dump() for rule in payload.assertions],
        include_dependencies=payload.include_dependencies,
    )
    return CaseDebugResponse(**result)


@router.post(
    "/api/cases/{case_id}/clone",
    response_model=TestCaseRead,
    status_code=status.HTTP_201_CREATED,
    summary="一键克隆测试用例（复制请求参数、提取规则与断言规则）",
)
def clone_case(case_id: int, db: Session = Depends(get_db)) -> TestCase:
    src = db.get(TestCase, case_id)
    if not src:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="TestCase not found")

    cloned = TestCase(
        project_id=src.project_id,
        endpoint_id=src.endpoint_id,
        name=f"{src.name} (副本)"[:150],
        category=src.category,
        order_index=src.order_index + 5,
        enabled=src.enabled,
        body_type=src.body_type or "json",
        request_headers=dict(src.request_headers or {}),
        path_params=dict(src.path_params or {}),
        request_params=dict(src.request_params or {}),
        request_body=src.request_body if src.request_body is not None else {},
        extractors=list(src.extractors or []),
        assertions=list(src.assertions or []),
        is_ai_generated=False,
    )
    db.add(cloned)
    db.commit()
    db.refresh(cloned)
    return cloned


@router.delete(
    "/api/cases/{case_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除测试用例",
)
def delete_case(case_id: int, db: Session = Depends(get_db)) -> Response:
    case = db.get(TestCase, case_id)
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="TestCase not found")

    db.delete(case)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
