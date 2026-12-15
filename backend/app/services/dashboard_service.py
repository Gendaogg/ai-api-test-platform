from datetime import datetime, timedelta
import math
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.endpoint import ApiEndpoint
from app.models.execution import ExecutionLog, ExecutionTask
from app.models.project import Project
from app.models.test_case import TestCase


def _pct(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round((numerator / denominator) * 100.0, 2)


def _percentile(values: list[int], q: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * q) - 1))
    return int(ordered[idx])


def get_project_dashboard(project_id: int, days: int, db: Session) -> dict[str, Any]:
    """聚合项目接口覆盖率、近 N 天通过率趋势、慢接口 P95 排行与未覆盖接口清单。"""
    if not db.get(Project, project_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found",
        )

    endpoints = list(
        db.execute(select(ApiEndpoint).where(ApiEndpoint.project_id == project_id))
        .scalars()
        .all()
    )
    cases = list(
        db.execute(select(TestCase).where(TestCase.project_id == project_id))
        .scalars()
        .all()
    )

    covered_ep_ids: set[int] = set()
    security_ep_ids: set[int] = set()
    category_counts = {"functional": 0, "boundary": 0, "security": 0}
    ai_cases = 0
    case_to_ep: dict[int, int] = {}

    for c in cases:
        covered_ep_ids.add(c.endpoint_id)
        case_to_ep[c.id] = c.endpoint_id
        if c.category in category_counts:
            category_counts[c.category] += 1
        if c.category == "security":
            security_ep_ids.add(c.endpoint_id)
        if c.is_ai_generated:
            ai_cases += 1

    since = datetime.now() - timedelta(days=days)
    recent_tasks = list(
        db.execute(
            select(ExecutionTask)
            .where(
                ExecutionTask.project_id == project_id,
                ExecutionTask.created_at >= since,
            )
            .order_by(ExecutionTask.created_at.asc(), ExecutionTask.id.asc())
        )
        .scalars()
        .all()
    )

    # 1. 按自然日聚合趋势
    daily_buckets: dict[str, dict[str, int]] = {}
    total_passed_all = 0
    total_ran_all = 0
    for t in recent_tasks:
        day_key = t.created_at.strftime("%Y-%m-%d") if t.created_at else "unknown"
        bucket = daily_buckets.setdefault(
            day_key,
            {"task_count": 0, "passed": 0, "failed": 0, "duration_sum": 0},
        )
        bucket["task_count"] += 1
        bucket["passed"] += t.passed_count
        bucket["failed"] += t.failed_count
        bucket["duration_sum"] += t.duration_ms
        total_passed_all += t.passed_count
        total_ran_all += t.passed_count + t.failed_count

    daily_trend = []
    for day_key in sorted(daily_buckets.keys()):
        b = daily_buckets[day_key]
        day_total = b["passed"] + b["failed"]
        daily_trend.append(
            {
                "date": day_key,
                "task_count": b["task_count"],
                "passed_count": b["passed"],
                "failed_count": b["failed"],
                "pass_rate": _pct(b["passed"], day_total),
                "avg_duration_ms": int(b["duration_sum"] / b["task_count"]) if b["task_count"] else 0,
            }
        )

    # 2. 慢接口 P95 排行（取最近 50 次任务日志控制内存）
    recent_task_ids = [t.id for t in recent_tasks[-50:]]
    logs = (
        list(
            db.execute(select(ExecutionLog).where(ExecutionLog.task_id.in_(recent_task_ids)))
            .scalars()
            .all()
        )
        if recent_task_ids
        else []
    )

    ep_by_id = {ep.id: ep for ep in endpoints}
    ep_latencies: dict[int, list[int]] = {}
    ep_failures: dict[int, int] = {}
    all_latencies: list[int] = []

    for lg in logs:
        all_latencies.append(lg.response_time_ms)
        ep_id = case_to_ep.get(lg.case_id)
        if ep_id is None or ep_id not in ep_by_id:
            continue
        ep_latencies.setdefault(ep_id, []).append(lg.response_time_ms)
        if lg.status != "passed":
            ep_failures[ep_id] = ep_failures.get(ep_id, 0) + 1

    slow_endpoints = []
    for ep_id, times in ep_latencies.items():
        ep = ep_by_id[ep_id]
        fails = ep_failures.get(ep_id, 0)
        slow_endpoints.append(
            {
                "endpoint_id": ep.id,
                "method": ep.method,
                "path": ep.path,
                "name": ep.name,
                "sample_count": len(times),
                "avg_ms": int(sum(times) / len(times)),
                "p95_ms": _percentile(times, 0.95),
                "max_ms": max(times),
                "fail_rate": _pct(fails, len(times)),
            }
        )
    slow_endpoints.sort(key=lambda item: (-item["p95_ms"], -item["avg_ms"]))

    uncovered_endpoints = [
        {
            "endpoint_id": ep.id,
            "method": ep.method,
            "path": ep.path,
            "name": ep.name,
        }
        for ep in endpoints
        if ep.id not in covered_ep_ids
    ]

    return {
        "project_id": project_id,
        "days": days,
        "overview": {
            "total_endpoints": len(endpoints),
            "covered_endpoints": len(covered_ep_ids & set(ep_by_id.keys())),
            "endpoint_coverage_rate": _pct(len(covered_ep_ids & set(ep_by_id.keys())), len(endpoints)),
            "security_covered_endpoints": len(security_ep_ids & set(ep_by_id.keys())),
            "total_cases": len(cases),
            "ai_generated_cases": ai_cases,
            "ai_case_ratio": _pct(ai_cases, len(cases)),
            "category_counts": category_counts,
            "recent_tasks_count": len(recent_tasks),
            "overall_pass_rate": _pct(total_passed_all, total_ran_all),
            "avg_response_time_ms": int(sum(all_latencies) / len(all_latencies)) if all_latencies else 0,
        },
        "daily_trend": daily_trend,
        "slow_endpoints": slow_endpoints[:8],
        "uncovered_endpoints": uncovered_endpoints,
    }


def compare_execution_tasks(
    base_task_id: int,
    target_task_id: int,
    db: Session,
) -> dict[str, Any]:
    """对比两次历史执行报告，识别新增回归失败、已修复用例、持续失败与耗时劣化。"""
    base_task = db.get(ExecutionTask, base_task_id)
    if not base_task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Base execution task {base_task_id} not found",
        )
    target_task = db.get(ExecutionTask, target_task_id)
    if not target_task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Target execution task {target_task_id} not found",
        )
    if base_task.project_id != target_task.project_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="只能对比同一项目下的两次测试报告",
        )

    base_logs = list(
        db.execute(
            select(ExecutionLog)
            .where(ExecutionLog.task_id == base_task_id)
            .order_by(ExecutionLog.id.asc())
        )
        .scalars()
        .all()
    )
    target_logs = list(
        db.execute(
            select(ExecutionLog)
            .where(ExecutionLog.task_id == target_task_id)
            .order_by(ExecutionLog.id.asc())
        )
        .scalars()
        .all()
    )

    base_map = {(lg.case_id, lg.case_name): lg for lg in base_logs}
    target_map = {(lg.case_id, lg.case_name): lg for lg in target_logs}

    new_failures: list[dict[str, Any]] = []
    fixed_cases: list[dict[str, Any]] = []
    persistent_failures: list[dict[str, Any]] = []
    latency_regressions: list[dict[str, Any]] = []

    for key, t_log in target_map.items():
        b_log = base_map.get(key)
        b_status = b_log.status if b_log else None
        t_status = t_log.status
        b_time = b_log.response_time_ms if b_log else None
        t_time = t_log.response_time_ms
        delta_ms = (t_time - b_time) if (b_time is not None) else None

        item = {
            "case_id": t_log.case_id,
            "case_name": t_log.case_name,
            "base_status": b_status,
            "target_status": t_status,
            "base_time_ms": b_time,
            "target_time_ms": t_time,
            "time_delta_ms": delta_ms,
            "target_response_status": t_log.response_status,
            "target_error": t_log.error_message,
        }

        if t_status != "passed":
            if b_status == "passed" or b_status is None:
                new_failures.append(item)
            else:
                persistent_failures.append(item)
        elif b_status is not None and b_status != "passed":
            fixed_cases.append(item)

        # 耗时劣化判定：相比基线增幅 >= 50% 且绝对增量 >= 100ms
        if b_time is not None and delta_ms is not None and delta_ms >= 100 and t_time >= b_time * 1.5:
            latency_regressions.append(item)

    latency_regressions.sort(key=lambda x: -(x["time_delta_ms"] or 0))

    base_rate = _pct(base_task.passed_count, base_task.total_count)
    target_rate = _pct(target_task.passed_count, target_task.total_count)
    return {
        "summary": {
            "base_task_id": base_task.id,
            "target_task_id": target_task.id,
            "base_pass_rate": base_rate,
            "target_pass_rate": target_rate,
            "pass_rate_delta": round(target_rate - base_rate, 2),
            "base_duration_ms": base_task.duration_ms,
            "target_duration_ms": target_task.duration_ms,
            "duration_delta_ms": target_task.duration_ms - base_task.duration_ms,
            "new_failure_count": len(new_failures),
            "fixed_count": len(fixed_cases),
            "persistent_failure_count": len(persistent_failures),
            "latency_regression_count": len(latency_regressions),
        },
        "new_failures": new_failures,
        "fixed_cases": fixed_cases,
        "persistent_failures": persistent_failures,
        "latency_regressions": latency_regressions,
        "meta": {"project_id": base_task.project_id},
    }
