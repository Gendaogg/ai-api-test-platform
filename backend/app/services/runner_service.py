from datetime import datetime
import logging
import time

import httpx
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import SSRFBlockedError, validate_outbound_url
from app.engine.context import RuntimeContext
from app.engine.executor import (
    CaseExecutor,
    CaseSpec,
    SuiteSpec,
    run_suites_concurrently,
)
from app.engine.lineage import CaseLineageInput, resolve_upstream_dependency_chain
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.execution import ExecutionLog, ExecutionTask
from app.models.project import Project
from app.models.suite import SuiteCase, TestSuite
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
            detail=f"环境 Base URL 触发 SSRF 安全拦截：{exc}",
        ) from exc

    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        unique_ids = list(dict.fromkeys(case_ids))
        stmt = stmt.where(TestCase.id.in_(unique_ids))
    else:
        unique_ids = None
        stmt = stmt.where(TestCase.enabled.is_(True))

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
                    path_params=c.path_params or {},
                    headers=c.request_headers or {},
                    params=c.request_params or {},
                    body=c.request_body if c.request_body is not None else {},
                    body_type=c.body_type or "json",
                    extractors=c.extractors or [],
                    assertions=c.assertions or [],
                )
            )

        # 初始化共享上下文与执行器，使用单个 httpx.Client 串行执行整条用例链
        ctx = RuntimeContext(env.variables or {})
        env_timeout = float(env.timeout_seconds or 10.0)
        env_verify_ssl = bool(env.verify_ssl)
        env_default_headers = env.default_headers or {}
        passed_count = 0
        failed_count = 0

        with httpx.Client(timeout=env_timeout, verify=env_verify_ssl) as client:
            executor = CaseExecutor(
                base_url=env.base_url,
                context=ctx,
                timeout=env_timeout,
                client=client,
                verify_ssl=env_verify_ssl,
                default_headers=env_default_headers,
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


def create_suites_execution_task(
    db: Session,
    project_id: int,
    env_id: int,
    suite_ids: list[int],
    trigger_source: str = "suite",
) -> tuple[ExecutionTask, list[int]]:
    """校验套件并创建套件并发执行任务（pending），返回 (task, 有序去重 suite_ids)。"""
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
            detail=f"环境 Base URL 触发 SSRF 安全拦截：{exc}",
        ) from exc

    ordered_suite_ids = list(dict.fromkeys(suite_ids))
    suites = list(
        db.execute(
            select(TestSuite).where(
                TestSuite.project_id == project_id,
                TestSuite.id.in_(ordered_suite_ids),
            )
        )
        .scalars()
        .all()
    )
    if len(suites) != len(ordered_suite_ids):
        found = {s.id for s in suites}
        missing = [sid for sid in ordered_suite_ids if sid not in found]
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Test suites not found in project {project_id}: {missing}",
        )

    links = list(
        db.execute(
            select(SuiteCase)
            .join(TestCase, SuiteCase.case_id == TestCase.id)
            .where(
                SuiteCase.suite_id.in_(ordered_suite_ids),
                TestCase.enabled.is_(True),
            )
        )
        .scalars()
        .all()
    )
    if not links:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Selected test suites contain no enabled test cases",
        )

    task = ExecutionTask(
        project_id=project_id,
        env_id=env_id,
        status="pending",
        trigger_source=trigger_source,
        total_count=len(links),
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task, ordered_suite_ids


def run_suites_execution_task(
    task_id: int,
    suite_ids: list[int],
    max_concurrency: int = 3,
) -> None:
    """BackgroundTasks 套件并发执行入口（严守工程红线：独立创建并关闭 SessionLocal）。"""
    db = SessionLocal()
    try:
        task = db.get(ExecutionTask, task_id)
        if not task:
            logger.error("ExecutionTask %s not found in suite background worker", task_id)
            return

        env = db.get(Environment, task.env_id)
        if not env:
            task.status = "failed"
            task.finished_at = datetime.now()
            db.commit()
            return

        task.status = "running"
        db.commit()
        task_start = time.perf_counter()

        suites_by_id = {
            s.id: s
            for s in db.execute(select(TestSuite).where(TestSuite.id.in_(suite_ids)))
            .scalars()
            .all()
        }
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
        cases_by_id = {
            c.id: c
            for c in db.execute(select(TestCase).where(TestCase.id.in_(case_ids)))
            .scalars()
            .all()
        }
        endpoint_ids = {c.endpoint_id for c in cases_by_id.values()}
        endpoints_by_id = {
            ep.id: ep
            for ep in db.execute(select(ApiEndpoint).where(ApiEndpoint.id.in_(endpoint_ids)))
            .scalars()
            .all()
        }

        links_by_suite: dict[int, list[SuiteCase]] = {sid: [] for sid in suite_ids}
        for link in links:
            if link.suite_id in links_by_suite:
                links_by_suite[link.suite_id].append(link)

        suite_specs: list[SuiteSpec] = []
        multi_suite = len(suite_ids) > 1
        for sid in suite_ids:
            suite = suites_by_id.get(sid)
            if not suite:
                continue
            case_specs: list[CaseSpec] = []
            for link in links_by_suite.get(sid, []):
                tc = cases_by_id.get(link.case_id)
                if not tc or not tc.enabled:
                    continue
                ep = endpoints_by_id.get(tc.endpoint_id)
                if not ep:
                    continue
                display_name = f"[{suite.name}] {tc.name}" if multi_suite else tc.name
                case_specs.append(
                    CaseSpec(
                        case_id=tc.id,
                        case_name=display_name[:150],
                        method=ep.method,
                        path=ep.path,
                        path_params=tc.path_params or {},
                        headers=tc.request_headers or {},
                        params=tc.request_params or {},
                        body=tc.request_body if tc.request_body is not None else {},
                        body_type=tc.body_type or "json",
                        extractors=tc.extractors or [],
                        assertions=tc.assertions or [],
                    )
                )
            if case_specs:
                suite_specs.append(
                    SuiteSpec(
                        suite_id=suite.id,
                        suite_name=suite.name,
                        cases=case_specs,
                        suite_vars=suite.variables or {},
                    )
                )

        # 所有数据库操作均在主工作线程中完成；引擎并发线程只跑纯 Python HTTP 执行
        suite_results = run_suites_concurrently(
            base_url=env.base_url,
            suites=suite_specs,
            env_vars=env.variables or {},
            timeout=float(env.timeout_seconds or 10.0),
            max_concurrency=max_concurrency,
            verify_ssl=bool(env.verify_ssl),
            default_headers=env.default_headers or {},
        )

        passed_count = 0
        failed_count = 0
        total_logs = 0
        for s_res in suite_results:
            for res in s_res.results:
                total_logs += 1
                if res.status == "passed":
                    passed_count += 1
                else:
                    failed_count += 1
                db.add(
                    ExecutionLog(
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
                )

        task.total_count = total_logs
        task.passed_count = passed_count
        task.failed_count = failed_count
        task.duration_ms = int((time.perf_counter() - task_start) * 1000)
        task.status = "completed"
        task.finished_at = datetime.now()
        db.commit()

    except Exception:
        logger.exception("Unhandled error while running Suite ExecutionTask %s", task_id)
        db.rollback()
        failed_task = db.get(ExecutionTask, task_id)
        if failed_task:
            failed_task.status = "failed"
            failed_task.finished_at = datetime.now()
            db.commit()
    finally:
        db.close()


def execute_case_debug_sync(
    *,
    db: Session,
    project_id: int,
    env_id: int,
    endpoint_id: int,
    case_id: int | None,
    name: str,
    body_type: str,
    request_headers: dict,
    request_params: dict,
    request_body: object,
    extractors: list[dict],
    assertions: list[dict],
    path_params: dict | None = None,
    include_dependencies: bool = False,
    http_client: httpx.Client | None = None,
) -> dict:
    """同步即时试跑单条用例（支持草稿参数与自动前置血缘依赖链，不写入正式报告表）。"""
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
            detail=f"环境 Base URL 触发 SSRF 安全拦截：{exc}",
        ) from exc

    target_ep = db.get(ApiEndpoint, endpoint_id)
    if not target_ep or target_ep.project_id != project_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Endpoint {endpoint_id} not found in project {project_id}",
        )

    dep_specs: list[CaseSpec] = []
    if include_dependencies:
        all_cases = list(
            db.execute(
                select(TestCase)
                .where(TestCase.project_id == project_id, TestCase.enabled.is_(True))
                .order_by(TestCase.order_index.asc(), TestCase.id.asc())
            )
            .scalars()
            .all()
        )
        ep_ids = {c.endpoint_id for c in all_cases}
        eps_by_id = (
            {
                ep.id: ep
                for ep in db.execute(select(ApiEndpoint).where(ApiEndpoint.id.in_(ep_ids)))
                .scalars()
                .all()
            }
            if ep_ids
            else {}
        )
        cases_by_id = {c.id: c for c in all_cases}

        candidate_inputs = [
            CaseLineageInput(
                case_id=c.id,
                case_name=c.name,
                order_index=c.order_index,
                path=eps_by_id[c.endpoint_id].path if c.endpoint_id in eps_by_id else "",
                path_params=c.path_params or {},
                headers=c.request_headers or {},
                params=c.request_params or {},
                body=c.request_body if c.request_body is not None else {},
                extractors=c.extractors or [],
                assertions=c.assertions or [],
            )
            for c in all_cases
            if case_id is None or c.id != case_id
        ]
        target_input = CaseLineageInput(
            case_id=case_id if case_id is not None else -1,
            case_name=name,
            order_index=999999,
            path=target_ep.path,
            path_params=path_params or {},
            headers=request_headers or {},
            params=request_params or {},
            body=request_body if request_body is not None else {},
            extractors=extractors or [],
            assertions=assertions or [],
        )
        dep_ids = resolve_upstream_dependency_chain(
            target_case=target_input,
            candidate_cases=candidate_inputs,
            env_var_names=set((env.variables or {}).keys()),
        )
        for dep_id in dep_ids:
            dep_case = cases_by_id.get(dep_id)
            if not dep_case:
                continue
            dep_ep = eps_by_id.get(dep_case.endpoint_id)
            if not dep_ep:
                continue
            dep_specs.append(
                CaseSpec(
                    case_id=dep_case.id,
                    case_name=dep_case.name,
                    method=dep_ep.method,
                    path=dep_ep.path,
                    path_params=dep_case.path_params or {},
                    headers=dep_case.request_headers or {},
                    params=dep_case.request_params or {},
                    body=dep_case.request_body if dep_case.request_body is not None else {},
                    body_type=dep_case.body_type or "json",
                    extractors=dep_case.extractors or [],
                    assertions=dep_case.assertions or [],
                )
            )

    target_spec = CaseSpec(
        case_id=case_id if case_id is not None else 0,
        case_name=name,
        method=target_ep.method,
        path=target_ep.path,
        path_params=path_params or {},
        headers=request_headers or {},
        params=request_params or {},
        body=request_body if request_body is not None else {},
        body_type=body_type or "json",
        extractors=extractors or [],
        assertions=assertions or [],
    )

    ctx = RuntimeContext(env.variables or {})
    env_timeout = float(env.timeout_seconds or 10.0)
    env_verify_ssl = bool(env.verify_ssl)
    env_default_headers = env.default_headers or {}

    all_specs = [*dep_specs, target_spec]
    started = time.perf_counter()
    executor = CaseExecutor(
        base_url=env.base_url,
        context=ctx,
        timeout=env_timeout,
        client=http_client,
        mask_secrets=True,
        verify_ssl=env_verify_ssl,
        default_headers=env_default_headers,
    )
    results = executor.run_suite(all_specs)
    total_ms = int((time.perf_counter() - started) * 1000)

    steps = []
    dep_len = len(dep_specs)
    for idx, res in enumerate(results):
        steps.append(
            {
                "case_id": res.case_id,
                "case_name": res.case_name,
                "is_dependency": idx < dep_len,
                "status": res.status,
                "request_snapshot": res.request_snapshot,
                "response_status": res.response_status,
                "response_time_ms": res.response_time_ms,
                "response_body": res.response_body,
                "extracted_vars": res.extracted_vars,
                "assertion_results": res.assertion_results,
                "error_message": res.error_message,
            }
        )

    target_step = steps[-1]
    return {
        "status": target_step["status"],
        "total_duration_ms": total_ms,
        "dependency_count": dep_len,
        "steps": steps,
        "target_result": target_step,
    }
