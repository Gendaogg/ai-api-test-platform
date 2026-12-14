from datetime import datetime
import logging
import time

import httpx
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.engine.context import RuntimeContext
from app.engine.executor import CaseExecutor, CaseSpec
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.execution import ExecutionLog, ExecutionTask
from app.models.project import Project
from app.models.test_case import TestCase

logger = logging.getLogger(__name__)


def create_execution_task(
    db: Session,
    project_id: int,
    env_id: int,
    case_ids: list[int] | None = None,
    trigger_source: str = "manual",
) -> tuple[ExecutionTask, list[int]]:
    """在请求线程中校验参数并创建一条 pending 状态的任务，返回 (task, 有序 case_ids)。"""
    if not db.get(Project, project_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )

    env = db.get(Environment, env_id)
    if not env or env.project_id != project_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Environment {env_id} not found in project {project_id}",
        )

    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        unique_ids = list(dict.fromkeys(case_ids))
        stmt = stmt.where(TestCase.id.in_(unique_ids))
    else:
        unique_ids = None

    # 严格按 order_index ASC, id ASC 排好链式执行顺序
    stmt = stmt.order_by(TestCase.order_index.asc(), TestCase.id.asc())
    cases = list(db.execute(stmt).scalars().all())

    if unique_ids is not None and len(cases) != len(unique_ids):
        found_ids = {c.id for c in cases}
        missing = [cid for cid in unique_ids if cid not in found_ids]
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Test cases not found in project {project_id}: {missing}",
        )

    if not cases:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"No test cases available to run in project {project_id}",
        )

    ordered_case_ids = [c.id for c in cases]
    task = ExecutionTask(
        project_id=project_id,
        env_id=env_id,
        status="pending",
        trigger_source=trigger_source,
        total_count=len(ordered_case_ids),
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task, ordered_case_ids


def run_execution_task(task_id: int, case_ids: list[int]) -> None:
    """BackgroundTasks 后台执行入口。

    【工程红线】严禁复用路由层注入的 db Session！
    必须在后台函数内部独立创建 SessionLocal()，并在 finally 中确保关闭。
    """
    db = SessionLocal()
    try:
        task = db.get(ExecutionTask, task_id)
        if not task:
            logger.error("ExecutionTask %s not found in background worker", task_id)
            return

        env = db.get(Environment, task.env_id)
        if not env:
            task.status = "failed"
            task.finished_at = datetime.now()
            db.commit()
            logger.error("Environment %s not found for task %s", task.env_id, task_id)
            return

        task.status = "running"
        db.commit()

        task_start = time.perf_counter()

        # 重新在独立会话中按 order_index ASC, id ASC 加载用例与关联接口
        cases = list(
            db.execute(
                select(TestCase)
                .where(TestCase.id.in_(case_ids))
                .order_by(TestCase.order_index.asc(), TestCase.id.asc())
            )
            .scalars()
            .all()
        )
        endpoint_ids = {c.endpoint_id for c in cases}
        endpoints_by_id = {
            ep.id: ep
            for ep in db.execute(
                select(ApiEndpoint).where(ApiEndpoint.id.in_(endpoint_ids))
            )
            .scalars()
            .all()
        }

        specs: list[CaseSpec] = []
        for c in cases:
            ep = endpoints_by_id.get(c.endpoint_id)
            if not ep:
                logger.warning("Skip case %s: endpoint %s missing", c.id, c.endpoint_id)
                continue
            specs.append(
                CaseSpec(
                    case_id=c.id,
                    case_name=c.name,
                    method=ep.method,
                    path=ep.path,
                    headers=c.request_headers or {},
                    params=c.request_params or {},
                    body=c.request_body if c.request_body is not None else {},
                    extractors=c.extractors or [],
                    assertions=c.assertions or [],
                )
            )

        # 初始化共享上下文与执行器，使用单个 httpx.Client 串行执行整条用例链
        ctx = RuntimeContext(env.variables or {})
        passed_count = 0
        failed_count = 0

        with httpx.Client(timeout=10.0) as client:
            executor = CaseExecutor(
                base_url=env.base_url,
                context=ctx,
                timeout=10.0,
                client=client,
            )
            for spec in specs:
                res = executor.run_case(spec, client=client)
                if res.status == "passed":
                    passed_count += 1
                else:
                    failed_count += 1

                log = ExecutionLog(
                    task_id=task.id,
                    case_id=res.case_id,
                    case_name=res.case_name,
                    status=res.status,
                    request_snapshot=res.request_snapshot,
                    response_status=res.response_status,
                    response_time_ms=res.response_time_ms,
                    response_body=res.response_body,
                    extracted_vars=res.extracted_vars,
                    assertion_results=res.assertion_results,
                    error_message=res.error_message,
                )
                db.add(log)
                db.commit()

        task.total_count = len(specs)
        task.passed_count = passed_count
        task.failed_count = failed_count
        task.duration_ms = int((time.perf_counter() - task_start) * 1000)
        task.status = "completed"
        task.finished_at = datetime.now()
        db.commit()

    except Exception:
        logger.exception("Unhandled error while running ExecutionTask %s", task_id)
        db.rollback()
        failed_task = db.get(ExecutionTask, task_id)
        if failed_task:
            failed_task.status = "failed"
            failed_task.finished_at = datetime.now()
            db.commit()
    finally:
        db.close()


def recover_zombie_tasks(db: Session | None = None) -> int:
    """服务启动自愈：将异常重启前遗留的 pending / running 僵尸任务标记为 failed。

    若调用方未传入 Session，内部独立创建 SessionLocal() 并在 finally 中关闭。
    """
    own_session = db is None
    session = SessionLocal() if own_session else db
    assert session is not None
    try:
        zombies = list(
            session.execute(
                select(ExecutionTask).where(ExecutionTask.status.in_(["pending", "running"]))
            )
            .scalars()
            .all()
        )
        if not zombies:
            return 0

        now = datetime.now()
        for task in zombies:
            # 按已落库的明细重新统计已跑完的通过/失败数，避免丢失重启前的部分进度
            logs = list(
                session.execute(
                    select(ExecutionLog).where(ExecutionLog.task_id == task.id)
                )
                .scalars()
                .all()
            )
            passed = sum(1 for item in logs if item.status == "passed")
            failed = sum(1 for item in logs if item.status != "passed")
            task.passed_count = passed
            task.failed_count = failed
            task.status = "failed"
            task.finished_at = now
            if task.duration_ms == 0 and task.created_at is not None:
                elapsed = int((now - task.created_at).total_seconds() * 1000)
                task.duration_ms = max(0, elapsed)

        session.commit()
        logger.warning(
            "Recovered %s interrupted execution task(s) (marked as failed on startup): %s",
            len(zombies),
            [t.id for t in zombies],
        )
        return len(zombies)
    except Exception:
        session.rollback()
        logger.exception("Failed to recover zombie execution tasks on startup")
        raise
    finally:
        if own_session:
            session.close()
