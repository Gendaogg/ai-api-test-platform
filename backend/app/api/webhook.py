import secrets

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models.environment import Environment
from app.models.project import Project
from app.schemas.task import TaskTriggerResponse, WebhookTriggerRequest
from app.services.runner_service import create_execution_task, run_execution_task

router = APIRouter(prefix="/api/webhook", tags=["Webhook"])


@router.post(
    "/trigger/{project_id}",
    response_model=TaskTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="CI/CD Webhook 触发项目全量回归测试",
)
def trigger_via_webhook(
    project_id: int,
    background_tasks: BackgroundTasks,
    x_webhook_token: str | None = Header(default=None, alias="X-Webhook-Token"),
    payload: WebhookTriggerRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> TaskTriggerResponse:
    # 1. 校验服务端是否已配置密钥，并用常量时间比较防止时序攻击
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

    # 2. 校验项目并确定运行环境（若未指定 env_id，则默认选用该项目第一个环境）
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

    # 3. 创建全量回归任务并丢入后台异步执行
    task, ordered_case_ids = create_execution_task(
        db=db,
        project_id=project_id,
        env_id=env_id,
        case_ids=None,
        trigger_source="webhook",
    )
    background_tasks.add_task(run_execution_task, task.id, ordered_case_ids)

    return TaskTriggerResponse(
        task_id=task.id,
        status=task.status,
        total_count=task.total_count,
        trigger_source=task.trigger_source,
        message="Webhook regression task queued",
    )
