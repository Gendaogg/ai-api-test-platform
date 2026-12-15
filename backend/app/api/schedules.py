from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.security import SSRFBlockedError, validate_outbound_url
from app.models.environment import Environment
from app.models.project import Project
from app.models.schedule import ScheduledJob
from app.models.suite import TestSuite
from app.schemas.schedule import (
    ScheduledJobCreate,
    ScheduledJobRead,
    ScheduledJobUpdate,
    ScheduleTriggerResponse,
    TestAlertResponse,
)
from app.services.alert_service import send_task_alert
from app.services.scheduler_service import (
    execute_scheduled_job,
    get_job_next_run_time,
    remove_job_from_scheduler,
    sync_job_to_scheduler,
)

router = APIRouter(tags=["Scheduled Patrol & Alerts"])


def _validate_alert_url_if_present(url: str | None) -> None:
    if not url or not url.strip():
        return
    try:
        validate_outbound_url(
            url,
            block_cloud_metadata=settings.ssrf_block_cloud_metadata,
            block_private_ips=settings.ssrf_block_private_ips,
            allowed_hosts=settings.ssrf_allowed_hosts,
        )
    except SSRFBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"告警 Webhook 地址触发 SSRF 安全拦截：{exc}",
        ) from exc


def _to_read(job: ScheduledJob) -> ScheduledJobRead:
    data = ScheduledJobRead.model_validate(job).model_dump()
    data["next_run_at"] = get_job_next_run_time(job.id)
    return ScheduledJobRead(**data)


@router.get(
    "/api/projects/{project_id}/schedules",
    response_model=list[ScheduledJobRead],
    summary="查询项目下的定时巡检任务列表",
)
def list_scheduled_jobs(
    project_id: int,
    db: Session = Depends(get_db),
) -> list[ScheduledJobRead]:
    if not db.get(Project, project_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    rows = list(
        db.execute(
            select(ScheduledJob)
            .where(ScheduledJob.project_id == project_id)
            .order_by(ScheduledJob.id.desc())
        )
        .scalars()
        .all()
    )
    return [_to_read(row) for row in rows]


@router.post(
    "/api/projects/{project_id}/schedules",
    response_model=ScheduledJobRead,
    status_code=status.HTTP_201_CREATED,
    summary="创建定时巡检与飞书/钉钉告警任务",
)
def create_scheduled_job(
    project_id: int,
    payload: ScheduledJobCreate,
    db: Session = Depends(get_db),
) -> ScheduledJobRead:
    if not db.get(Project, project_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    env = db.get(Environment, payload.env_id)
    if not env or env.project_id != project_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Environment {payload.env_id} does not belong to project {project_id}",
        )
    if payload.suite_id is not None:
        suite = db.get(TestSuite, payload.suite_id)
        if not suite or suite.project_id != project_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"TestSuite {payload.suite_id} does not belong to project {project_id}",
            )

    _validate_alert_url_if_present(payload.alert_webhook_url)

    job = ScheduledJob(
        project_id=project_id,
        env_id=payload.env_id,
        suite_id=payload.suite_id,
        name=payload.name.strip(),
        cron_expr=payload.cron_expr,
        enabled=payload.enabled,
        alert_channel=payload.alert_channel,
        alert_webhook_url=(payload.alert_webhook_url or "").strip() or None,
        alert_on_failure_only=payload.alert_on_failure_only,
        pass_rate_threshold=payload.pass_rate_threshold,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    sync_job_to_scheduler(job)
    return _to_read(job)


@router.put(
    "/api/schedules/{job_id}",
    response_model=ScheduledJobRead,
    summary="更新定时巡检任务配置并热同步调度器",
)
def update_scheduled_job(
    job_id: int,
    payload: ScheduledJobUpdate,
    db: Session = Depends(get_db),
) -> ScheduledJobRead:
    job = db.get(ScheduledJob, job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ScheduledJob not found")

    updates = payload.model_dump(exclude_unset=True)
    if "env_id" in updates and updates["env_id"] is not None:
        env = db.get(Environment, updates["env_id"])
        if not env or env.project_id != job.project_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Environment does not belong to project",
            )
    if "suite_id" in updates and updates["suite_id"] is not None:
        suite = db.get(TestSuite, updates["suite_id"])
        if not suite or suite.project_id != job.project_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="TestSuite does not belong to project",
            )
    if "alert_webhook_url" in updates:
        _validate_alert_url_if_present(updates["alert_webhook_url"])

    for k, v in updates.items():
        if k == "name" and isinstance(v, str):
            v = v.strip()
        if k == "alert_webhook_url" and isinstance(v, str):
            v = v.strip() or None
        setattr(job, k, v)

    if job.alert_channel != "none" and not job.alert_webhook_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"启用 {job.alert_channel} 告警通道时必须配置 alert_webhook_url",
        )

    db.commit()
    db.refresh(job)
    sync_job_to_scheduler(job)
    return _to_read(job)


@router.delete(
    "/api/schedules/{job_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除定时巡检任务",
)
def delete_scheduled_job(job_id: int, db: Session = Depends(get_db)) -> Response:
    job = db.get(ScheduledJob, job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ScheduledJob not found")
    remove_job_from_scheduler(job_id)
    db.delete(job)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/api/schedules/{job_id}/trigger",
    response_model=ScheduleTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="立即手动触发一次定时巡检任务",
)
def trigger_scheduled_job_now(
    job_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> ScheduleTriggerResponse:
    job = db.get(ScheduledJob, job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ScheduledJob not found")
    background_tasks.add_task(execute_scheduled_job, job.id)
    return ScheduleTriggerResponse(job_id=job.id, message=f"巡检任务「{job.name}」已加入后台队列执行")


@router.post(
    "/api/schedules/{job_id}/test-alert",
    response_model=TestAlertResponse,
    summary="发送一条测试告警消息验证飞书/钉钉 Webhook 连通性",
)
def test_schedule_alert(job_id: int, db: Session = Depends(get_db)) -> TestAlertResponse:
    job = db.get(ScheduledJob, job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ScheduledJob not found")
    if job.alert_channel == "none" or not job.alert_webhook_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该巡检任务未配置告警通道或 Webhook 地址",
        )
    res = send_task_alert(
        channel=job.alert_channel,
        webhook_url=job.alert_webhook_url,
        task_summary={
            "id": 0,
            "status": "completed",
            "total_count": 3,
            "passed_count": 2,
            "failed_count": 1,
            "duration_ms": 320,
        },
        failed_cases=["[连通性测试] 示例失败用例"],
        job_name=f"{job.name} (测试通知)",
    )
    return TestAlertResponse(**res)
