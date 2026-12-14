from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, status
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.project import Project
from app.models.suite import SuiteCase, TestSuite
from app.models.test_case import TestCase
from app.schemas.suite import (
    SuiteCaseDetail,
    SuiteCaseItem,
    SuiteCreate,
    SuiteRead,
    SuiteRunRequest,
    SuiteUpdate,
)
from app.schemas.task import TaskTriggerResponse
from app.services.runner_service import (
    create_suites_execution_task,
    run_suites_execution_task,
)

router = APIRouter(tags=["Test Suites"])


def _validate_suite_cases(project_id: int, items: list[SuiteCaseItem], db: Session) -> None:
    if not items:
        return
    case_ids = {item.case_id for item in items}
    found = {
        c.id
        for c in db.execute(
            select(TestCase).where(
                TestCase.project_id == project_id,
                TestCase.id.in_(case_ids),
            )
        )
        .scalars()
        .all()
    }
    missing = sorted(case_ids - found)
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Test cases not found in project {project_id}: {missing}",
        )


def _serialize_suites(suites: list[TestSuite], db: Session) -> list[SuiteRead]:
    if not suites:
        return []

    suite_ids = [s.id for s in suites]
    links = list(
        db.execute(
            select(SuiteCase)
            .where(SuiteCase.suite_id.in_(suite_ids))
            .order_by(SuiteCase.order_index.asc(), SuiteCase.id.asc())
        )
        .scalars()
        .all()
    )
    case_ids = {link.case_id for link in links}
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

    details_by_suite: dict[int, list[SuiteCaseDetail]] = {sid: [] for sid in suite_ids}
    for link in links:
        tc = cases_by_id.get(link.case_id)
        if not tc:
            continue
        details_by_suite[link.suite_id].append(
            SuiteCaseDetail(
                case_id=tc.id,
                order_index=link.order_index,
                case_name=tc.name,
                category=tc.category,
                endpoint_id=tc.endpoint_id,
            )
        )

    result: list[SuiteRead] = []
    for s in suites:
        case_details = details_by_suite.get(s.id, [])
        result.append(
            SuiteRead(
                id=s.id,
                project_id=s.project_id,
                name=s.name,
                description=s.description,
                variables=s.variables or {},
                created_at=s.created_at,
                case_count=len(case_details),
                cases=case_details,
            )
        )
    return result


@router.get(
    "/api/projects/{project_id}/suites",
    response_model=list[SuiteRead],
    summary="获取项目下的测试套件列表",
)
def list_suites(project_id: int, db: Session = Depends(get_db)) -> list[SuiteRead]:
    if not db.get(Project, project_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )
    suites = list(
        db.execute(
            select(TestSuite)
            .where(TestSuite.project_id == project_id)
            .order_by(TestSuite.id.desc())
        )
        .scalars()
        .all()
    )
    return _serialize_suites(suites, db)


@router.post(
    "/api/projects/{project_id}/suites",
    response_model=SuiteRead,
    status_code=status.HTTP_201_CREATED,
    summary="创建测试套件并绑定有序用例",
)
def create_suite(
    project_id: int,
    payload: SuiteCreate,
    db: Session = Depends(get_db),
) -> SuiteRead:
    if not db.get(Project, project_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )
    _validate_suite_cases(project_id, payload.cases, db)

    suite = TestSuite(
        project_id=project_id,
        name=payload.name.strip(),
        description=payload.description,
        variables=payload.variables or {},
    )
    db.add(suite)
    db.flush()

    for idx, item in enumerate(payload.cases):
        db.add(
            SuiteCase(
                suite_id=suite.id,
                case_id=item.case_id,
                order_index=item.order_index if item.order_index is not None else (idx + 1) * 10,
            )
        )

    db.commit()
    db.refresh(suite)
    return _serialize_suites([suite], db)[0]


@router.get(
    "/api/suites/{suite_id}",
    response_model=SuiteRead,
    summary="获取单个测试套件详情",
)
def get_suite(suite_id: int, db: Session = Depends(get_db)) -> SuiteRead:
    suite = db.get(TestSuite, suite_id)
    if not suite:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="TestSuite not found")
    return _serialize_suites([suite], db)[0]


@router.put(
    "/api/suites/{suite_id}",
    response_model=SuiteRead,
    summary="更新测试套件及其绑定的用例编排",
)
def update_suite(
    suite_id: int,
    payload: SuiteUpdate,
    db: Session = Depends(get_db),
) -> SuiteRead:
    suite = db.get(TestSuite, suite_id)
    if not suite:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="TestSuite not found")

    if payload.cases is not None:
        _validate_suite_cases(suite.project_id, payload.cases, db)

    if payload.name is not None:
        suite.name = payload.name.strip()
    if payload.description is not None:
        suite.description = payload.description
    if payload.variables is not None:
        suite.variables = payload.variables

    if payload.cases is not None:
        db.execute(delete(SuiteCase).where(SuiteCase.suite_id == suite_id))
        for idx, item in enumerate(payload.cases):
            db.add(
                SuiteCase(
                    suite_id=suite.id,
                    case_id=item.case_id,
                    order_index=item.order_index if item.order_index is not None else (idx + 1) * 10,
                )
            )

    db.commit()
    db.refresh(suite)
    return _serialize_suites([suite], db)[0]


@router.delete(
    "/api/suites/{suite_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除测试套件（仅解除绑定，不删除原始用例）",
)
def delete_suite(suite_id: int, db: Session = Depends(get_db)) -> Response:
    suite = db.get(TestSuite, suite_id)
    if not suite:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="TestSuite not found")
    db.delete(suite)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/api/tasks/run-suites",
    response_model=TaskTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="并发执行多个测试套件（套件内串行保依赖，套件间上下文隔离）",
)
def trigger_suites_run(
    payload: SuiteRunRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> TaskTriggerResponse:
    task, ordered_suite_ids = create_suites_execution_task(
        db=db,
        project_id=payload.project_id,
        env_id=payload.env_id,
        suite_ids=payload.suite_ids,
    )
    background_tasks.add_task(
        run_suites_execution_task,
        task.id,
        ordered_suite_ids,
        payload.max_concurrency,
    )
    return TaskTriggerResponse(
        task_id=task.id,
        status=task.status,
        total_count=task.total_count,
        trigger_source=task.trigger_source,
        message=f"Queued {len(ordered_suite_ids)} suite(s) with max_concurrency={payload.max_concurrency}",
    )
