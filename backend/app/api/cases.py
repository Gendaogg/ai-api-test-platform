from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.endpoint import ApiEndpoint
from app.models.project import Project
from app.models.test_case import TestCase
from app.schemas.test_case import (
    TestCaseBatchCreate,
    TestCaseBatchDelete,
    TestCaseBatchDeleteResponse,
    TestCaseCreate,
    TestCaseRead,
    TestCaseUpdate,
)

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
