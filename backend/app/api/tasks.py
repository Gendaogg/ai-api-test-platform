from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.endpoint import ApiEndpoint
from app.models.execution import ExecutionLog, ExecutionTask
from app.models.project import Project
from app.models.test_case import TestCase
from app.schemas.ai import AIDiagnoseRequest, AIDiagnoseResponse
from app.schemas.task import (
    ExecutionLogRead,
    ExecutionTaskDetail,
    ExecutionTaskSummary,
    TaskRunRequest,
    TaskTriggerResponse,
)
from app.services.ai_service import AIConfigError, AIServiceError, diagnose_failed_log
from app.services.report_export import build_junit_xml
from app.services.runner_service import create_execution_task, run_execution_task

router = APIRouter(tags=["Execution Tasks"])


@router.post(
    "/api/tasks/run",
    response_model=TaskTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="异步触发测试用例集执行",
)
def trigger_task_run(
    payload: TaskRunRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> TaskTriggerResponse:
    task, ordered_case_ids = create_execution_task(
        db=db,
        project_id=payload.project_id,
        env_id=payload.env_id,
        case_ids=payload.case_ids,
        trigger_source="manual",
    )

    # 只传纯整数 ID 给后台任务，不传 ORM 对象或路由层 db Session
    background_tasks.add_task(run_execution_task, task.id, ordered_case_ids)

    return TaskTriggerResponse(
        task_id=task.id,
        status=task.status,
        total_count=task.total_count,
        trigger_source=task.trigger_source,
        message="Execution task queued",
    )


@router.get(
    "/api/projects/{project_id}/tasks",
    response_model=list[ExecutionTaskSummary],
    summary="查询项目历史测试报告列表",
)
def list_project_tasks(
    project_id: int,
    db: Session = Depends(get_db),
) -> list[ExecutionTask]:
    if not db.get(Project, project_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )

    stmt = (
        select(ExecutionTask)
        .where(ExecutionTask.project_id == project_id)
        .order_by(ExecutionTask.id.desc())
    )
    return list(db.execute(stmt).scalars().all())


@router.get(
    "/api/tasks/{task_id}",
    response_model=ExecutionTaskDetail,
    summary="查询执行任务状态、汇总数据与全部执行明细",
)
def get_task_detail(
    task_id: int,
    db: Session = Depends(get_db),
) -> ExecutionTaskDetail:
    task = db.get(ExecutionTask, task_id)
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution task {task_id} not found",
        )

    logs = list(
        db.execute(
            select(ExecutionLog)
            .where(ExecutionLog.task_id == task_id)
            .order_by(ExecutionLog.id.asc())
        )
        .scalars()
        .all()
    )

    summary = ExecutionTaskSummary.model_validate(task)
    return ExecutionTaskDetail(
        **summary.model_dump(),
        logs=[ExecutionLogRead.model_validate(log) for log in logs],
    )


@router.get(
    "/api/tasks/{task_id}/junit.xml",
    summary="导出标准 JUnit XML 测试报告（供 GitHub Actions / GitLab CI / Jenkins 解析）",
    responses={
        200: {
            "content": {"application/xml": {}},
            "description": "标准 JUnit XML 报告文件",
        }
    },
)
def export_task_junit_xml(
    task_id: int,
    db: Session = Depends(get_db),
) -> Response:
    task = db.get(ExecutionTask, task_id)
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution task {task_id} not found",
        )

    project = db.get(Project, task.project_id)
    logs = list(
        db.execute(
            select(ExecutionLog)
            .where(ExecutionLog.task_id == task_id)
            .order_by(ExecutionLog.id.asc())
        )
        .scalars()
        .all()
    )

    task_dict = {
        "id": task.id,
        "project_id": task.project_id,
        "env_id": task.env_id,
        "status": task.status,
        "trigger_source": task.trigger_source,
        "duration_ms": task.duration_ms,
        "created_at": task.created_at,
    }
    log_dicts = [ExecutionLogRead.model_validate(log).model_dump() for log in logs]

    xml_content = build_junit_xml(
        task=task_dict,
        logs=log_dicts,
        project_name=project.name if project else None,
    )
    return Response(
        content=xml_content,
        media_type="application/xml; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="task-{task_id}-junit.xml"'
        },
    )


@router.post(
    "/api/logs/{log_id}/ai-diagnose",
    response_model=AIDiagnoseResponse,
    summary="对单条失败执行明细触发 AI 根因诊断（自动落库缓存）",
)
def ai_diagnose_execution_log(
    log_id: int,
    payload: AIDiagnoseRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> AIDiagnoseResponse:
    log = db.get(ExecutionLog, log_id)
    if not log:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution log {log_id} not found",
        )

    if log.status == "passed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该条用例已通过，无需进行失败归因诊断",
        )

    req = payload or AIDiagnoseRequest()

    # 命中缓存时毫秒级直接返回，避免重复消耗大模型 Token
    if log.ai_diagnosis and not req.force_refresh:
        return AIDiagnoseResponse(
            log_id=log.id,
            case_name=log.case_name,
            status=log.status,
            cached=True,
            model=None,
            diagnosis=log.ai_diagnosis,
        )

    # 查询关联接口定义作为诊断上下文（若原用例/接口被删则自动跳过）
    endpoint_info = None
    test_case = db.get(TestCase, log.case_id)
    if test_case:
        endpoint = db.get(ApiEndpoint, test_case.endpoint_id)
        if endpoint:
            endpoint_info = {
                "name": endpoint.name,
                "method": endpoint.method,
                "path": endpoint.path,
                "headers_schema": endpoint.headers_schema,
                "params_schema": endpoint.params_schema,
                "body_schema": endpoint.body_schema,
                "description": endpoint.description,
            }

    log_context = {
        "case_name": log.case_name,
        "status": log.status,
        "request_snapshot": log.request_snapshot,
        "response_status": log.response_status,
        "response_time_ms": log.response_time_ms,
        "response_body": log.response_body,
        "assertion_results": log.assertion_results,
        "error_message": log.error_message,
    }

    try:
        diagnosis, model_name = diagnose_failed_log(
            log_context=log_context,
            endpoint_info=endpoint_info,
            model=req.model.strip() if req.model else None,
        )
    except AIConfigError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except AIServiceError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    # 诊断结果持久化缓存到 execution_logs.ai_diagnosis
    log.ai_diagnosis = diagnosis
    db.commit()

    return AIDiagnoseResponse(
        log_id=log.id,
        case_name=log.case_name,
        status=log.status,
        cached=False,
        model=model_name,
        diagnosis=diagnosis,
    )
