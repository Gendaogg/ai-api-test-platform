import secrets

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models.environment import Environment
from app.models.execution import ExecutionLog, ExecutionTask
from app.models.project import Project
from app.schemas.task import (
    ExecutionLogRead,
    ExecutionTaskSummary,
    TaskTriggerResponse,
    WebhookTriggerRequest,
)
from app.services.report_export import build_junit_xml
from app.services.runner_service import (
    create_execution_task,
    create_suites_execution_task,
    run_execution_task,
    run_suites_execution_task,
)

router = APIRouter(prefix="/api/webhook", tags=["Webhook"])


def verify_webhook_token(
    x_webhook_token: str | None = Header(default=None, alias="X-Webhook-Token"),
) -> None:
    """校验 CI/CD 请求头中的 X-Webhook-Token（常量时间比较防时序攻击）。"""
    if not settings.webhook_token:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WEBHOOK_TOKEN is not configured on the server",
        )
    if not x_webhook_token or not secrets.compare_digest(
        x_webhook_token, settings.webhook_token
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Webhook-Token",
        )


@router.post(
    "/trigger/{project_id}",
    response_model=TaskTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="CI/CD Webhook 触发项目全量回归或指定套件回归测试",
)
def trigger_via_webhook(
    project_id: int,
    background_tasks: BackgroundTasks,
    _: None = Depends(verify_webhook_token),
    payload: WebhookTriggerRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> TaskTriggerResponse:
    # 1. 校验项目并确定运行环境（若未指定 env_id，则默认选用该项目第一个环境）
    if not db.get(Project, project_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )

    env_id = payload.env_id if payload and payload.env_id is not None else None
    if env_id is None:
        first_env = db.execute(
            select(Environment)
            .where(Environment.project_id == project_id)
            .order_by(Environment.id.asc())
        ).scalars().first()
        if not first_env:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Project {project_id} has no environment configured",
            )
        env_id = first_env.id

    # 2. 按是否指定 suite_ids 分别走套件并发回归或项目全量回归
    suite_ids = payload.suite_ids if payload and payload.suite_ids else None
    if suite_ids:
        task, ordered_suite_ids = create_suites_execution_task(
            db=db,
            project_id=project_id,
            env_id=env_id,
            suite_ids=suite_ids,
            trigger_source="webhook",
        )
        background_tasks.add_task(run_suites_execution_task, task.id, ordered_suite_ids)
        message = f"Webhook suite regression task queued ({len(ordered_suite_ids)} suite(s))"
    else:
        task, ordered_case_ids = create_execution_task(
            db=db,
            project_id=project_id,
            env_id=env_id,
            case_ids=None,
            trigger_source="webhook",
        )
        background_tasks.add_task(run_execution_task, task.id, ordered_case_ids)
        message = "Webhook regression task queued"

    return TaskTriggerResponse(
        task_id=task.id,
        status=task.status,
        total_count=task.total_count,
        trigger_source=task.trigger_source,
        message=message,
    )


@router.get(
    "/tasks/{task_id}",
    response_model=ExecutionTaskSummary,
    summary="CI/CD 轮询测试任务执行状态与汇总结果（免 JWT，使用 X-Webhook-Token）",
)
def get_webhook_task_status(
    task_id: int,
    _: None = Depends(verify_webhook_token),
    db: Session = Depends(get_db),
) -> ExecutionTaskSummary:
    task = db.get(ExecutionTask, task_id)
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution task {task_id} not found",
        )

    env = db.get(Environment, task.env_id)
    summary = ExecutionTaskSummary.model_validate(task)
    summary.env_name = env.name if env else None
    return summary


@router.get(
    "/tasks/{task_id}/junit.xml",
    summary="CI/CD 导出标准 JUnit XML 测试报告（免 JWT，使用 X-Webhook-Token）",
    responses={
        200: {
            "content": {"application/xml": {}},
            "description": "标准 JUnit XML 报告文件",
        }
    },
)
def export_webhook_task_junit_xml(
    task_id: int,
    _: None = Depends(verify_webhook_token),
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
