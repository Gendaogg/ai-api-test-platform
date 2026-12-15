from datetime import datetime
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.execution import ExecutionLog, ExecutionTask
from app.models.schedule import ScheduledJob
from app.services.alert_service import send_task_alert, should_dispatch_alert
from app.services.runner_service import (
    create_execution_task,
    create_suites_execution_task,
    run_execution_task,
    run_suites_execution_task,
)

logger = logging.getLogger(__name__)

_scheduler: BackgroundScheduler | None = None


def _apscheduler_job_id(job_id: int) -> str:
    return f"scheduled_job_{job_id}"


def execute_scheduled_job(job_id: int) -> int | None:
    """定时巡检执行入口（严守后台任务会话隔离红线：独立 SessionLocal + finally 关闭）。"""
    db = SessionLocal()
    task_id: int | None = None
    try:
        job = db.get(ScheduledJob, job_id)
        if not job:
            logger.warning("ScheduledJob %s not found, skipping run", job_id)
            return None

        job_name = job.name
        project_id = job.project_id
        env_id = job.env_id
        suite_id = job.suite_id
        alert_channel = job.alert_channel
        alert_webhook_url = job.alert_webhook_url
        alert_on_failure_only = job.alert_on_failure_only
        pass_rate_threshold = job.pass_rate_threshold

        # 1. 创建任务记录
        if suite_id is not None:
            task, ordered_suite_ids = create_suites_execution_task(
                db=db,
                project_id=project_id,
                env_id=env_id,
                suite_ids=[suite_id],
            )
            task.trigger_source = "schedule"
            db.commit()
            task_id = task.id
            db.close()
            # 2. 执行套件任务（内部自管 SessionLocal）
            run_suites_execution_task(task_id, ordered_suite_ids, max_concurrency=1)
        else:
            task, ordered_case_ids = create_execution_task(
                db=db,
                project_id=project_id,
                env_id=env_id,
                case_ids=None,
                trigger_source="schedule",
            )
            task_id = task.id
            db.close()
            # 2. 执行全量回归任务（内部自管 SessionLocal）
            run_execution_task(task_id, ordered_case_ids)

        # 3. 回查最终结果并更新巡检状态 + 按策略推送飞书/钉钉告警
        db = SessionLocal()
        finished_task = db.get(ExecutionTask, task_id)
        refreshed_job = db.get(ScheduledJob, job_id)
        if refreshed_job and finished_task:
            refreshed_job.last_run_at = datetime.now()
            refreshed_job.last_task_id = finished_task.id
            refreshed_job.last_status = (
                "passed"
                if finished_task.status == "completed" and finished_task.failed_count == 0
                else "failed"
            )
            db.commit()

            if alert_channel != "none" and alert_webhook_url:
                if should_dispatch_alert(
                    passed_count=finished_task.passed_count,
                    total_count=finished_task.total_count,
                    failed_count=finished_task.failed_count,
                    task_status=finished_task.status,
                    alert_on_failure_only=alert_on_failure_only,
                    pass_rate_threshold=pass_rate_threshold,
                ):
                    failed_logs = list(
                        db.execute(
                            select(ExecutionLog).where(
                                ExecutionLog.task_id == finished_task.id,
                                ExecutionLog.status != "passed",
                            )
                        )
                        .scalars()
                        .all()
                    )
                    send_task_alert(
                        channel=alert_channel,
                        webhook_url=alert_webhook_url,
                        task_summary={
                            "id": finished_task.id,
                            "status": finished_task.status,
                            "total_count": finished_task.total_count,
                            "passed_count": finished_task.passed_count,
                            "failed_count": finished_task.failed_count,
                            "duration_ms": finished_task.duration_ms,
                        },
                        failed_cases=[item.case_name for item in failed_logs],
                        job_name=job_name,
                    )
        return task_id
    except Exception:
        logger.exception("ScheduledJob %s execution failed", job_id)
        return task_id
    finally:
        db.close()


def sync_job_to_scheduler(job: ScheduledJob) -> None:
    """将数据库中的巡检规则同步到内存 APScheduler。"""
    if _scheduler is None or not _scheduler.running:
        return
    ap_id = _apscheduler_job_id(job.id)
    if not job.enabled:
        if _scheduler.get_job(ap_id):
            _scheduler.remove_job(ap_id)
        return

    try:
        trigger = CronTrigger.from_crontab(job.cron_expr)
    except ValueError as exc:
        logger.warning("Skip invalid cron '%s' for ScheduledJob %s: %s", job.cron_expr, job.id, exc)
        return

    _scheduler.add_job(
        execute_scheduled_job,
        trigger=trigger,
        args=[job.id],
        id=ap_id,
        name=job.name,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )


def remove_job_from_scheduler(job_id: int) -> None:
    if _scheduler is None or not _scheduler.running:
        return
    ap_id = _apscheduler_job_id(job_id)
    if _scheduler.get_job(ap_id):
        _scheduler.remove_job(ap_id)


def get_job_next_run_time(job_id: int) -> datetime | None:
    if _scheduler is None or not _scheduler.running:
        return None
    ap_job = _scheduler.get_job(_apscheduler_job_id(job_id))
    return ap_job.next_run_time if ap_job else None


def start_scheduler() -> None:
    """启动轻量 APScheduler 后台调度器并加载所有已启用的巡检任务。"""
    global _scheduler
    if not settings.scheduler_enabled:
        logger.info("Scheduler disabled by SCHEDULER_ENABLED=false")
        return
    if _scheduler is not None and _scheduler.running:
        return

    _scheduler = BackgroundScheduler()
    _scheduler.start()

    db = SessionLocal()
    try:
        jobs = list(
            db.execute(select(ScheduledJob).where(ScheduledJob.enabled.is_(True)))
            .scalars()
            .all()
        )
        for job in jobs:
            sync_job_to_scheduler(job)
        logger.info("APScheduler started and loaded %s enabled scheduled job(s)", len(jobs))
    finally:
        db.close()


def shutdown_scheduler() -> None:
    """优雅关闭后台调度器。"""
    global _scheduler
    if _scheduler is not None:
        try:
            if _scheduler.running:
                _scheduler.shutdown(wait=False)
        finally:
            _scheduler = None
