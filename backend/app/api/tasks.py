from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.endpoint import ApiEndpoint
from app.models.environment import Environment
from app.models.execution import ExecutionLog, ExecutionTask
from app.models.project import Project
from app.models.test_case import TestCase
from app.schemas.ai import (
    AICaseHealRequest,
    AICaseHealResponse,
    AIDiagnoseRequest,
    AIDiagnoseResponse,
    AITaskSummaryRequest,
    AITaskSummaryResponse,
    ApplyCaseHealRequest,
    ApplyCaseHealResponse,
    FailureClusterRead,
)
from app.schemas.task import (
    ExecutionLogRead,
    ExecutionTaskDetail,
    ExecutionTaskSummary,
    TaskRerunRequest,
    TaskRunRequest,
    TaskTriggerResponse,
)
from app.services.ai_service import (
    AIConfigError,
    AIServiceError,
    cluster_failed_logs,
    diagnose_failed_log,
    generate_case_heal_patch,
    summarize_task_failures,
)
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
    summary="查询项目历史测试报告列表（含执行环境名）",
)
def list_project_tasks(
    project_id: int,
    db: Session = Depends(get_db),
) -> list[ExecutionTaskSummary]:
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
    tasks = list(db.execute(stmt).scalars().all())
    env_ids = {t.env_id for t in tasks}
    env_map = (
        {
            e.id: e.name
            for e in db.execute(select(Environment).where(Environment.id.in_(env_ids)))
            .scalars()
            .all()
        }
        if env_ids
        else {}
    )
    return [
        ExecutionTaskSummary(
            **ExecutionTaskSummary.model_validate(t).model_dump(exclude={"env_name"}),
            env_name=env_map.get(t.env_id),
        )
        for t in tasks
    ]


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
    env = db.get(Environment, task.env_id)

    summary = ExecutionTaskSummary.model_validate(task)
    summary.env_name = env.name if env else None
    return ExecutionTaskDetail(
        **summary.model_dump(),
        logs=[ExecutionLogRead.model_validate(log) for log in logs],
    )


@router.post(
    "/api/tasks/{task_id}/rerun",
    response_model=TaskTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="从历史报告一键重跑（支持重跑全部原用例或仅重跑失败用例）",
)
def rerun_execution_task(
    task_id: int,
    background_tasks: BackgroundTasks,
    payload: TaskRerunRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> TaskTriggerResponse:
    orig_task = db.get(ExecutionTask, task_id)
    if not orig_task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution task {task_id} not found",
        )

    req = payload or TaskRerunRequest()
    logs = list(
        db.execute(
            select(ExecutionLog)
            .where(ExecutionLog.task_id == task_id)
            .order_by(ExecutionLog.id.asc())
        )
        .scalars()
        .all()
    )
    if req.failed_only:
        candidate_ids = list(
            dict.fromkeys(lg.case_id for lg in logs if lg.status != "passed")
        )
        if not candidate_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该次报告没有失败或异常用例可重跑",
            )
    else:
        candidate_ids = list(dict.fromkeys(lg.case_id for lg in logs))

    # 过滤掉已被删除的旧用例 ID；若原报告尚无日志则回退为项目全量运行
    target_case_ids: list[int] | None = None
    if candidate_ids:
        existing_ids = {
            c.id
            for c in db.execute(
                select(TestCase).where(
                    TestCase.project_id == orig_task.project_id,
                    TestCase.id.in_(candidate_ids),
                )
            )
            .scalars()
            .all()
        }
        target_case_ids = [cid for cid in candidate_ids if cid in existing_ids]
        if not target_case_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="原报告关联的测试用例均已被删除，无法重跑",
            )

    target_env_id = req.env_id if req.env_id is not None else orig_task.env_id
    new_task, ordered_case_ids = create_execution_task(
        db=db,
        project_id=orig_task.project_id,
        env_id=target_env_id,
        case_ids=target_case_ids,
        trigger_source="rerun",
    )
    background_tasks.add_task(run_execution_task, new_task.id, ordered_case_ids)

    mode_label = "仅重跑失败用例" if req.failed_only else "重跑原任务用例"
    return TaskTriggerResponse(
        task_id=new_task.id,
        status=new_task.status,
        total_count=new_task.total_count,
        trigger_source=new_task.trigger_source,
        message=f"已提交{mode_label}（共 {new_task.total_count} 条，基于 Task #{task_id}）",
    )


@router.delete(
    "/api/tasks/{task_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除历史测试报告（运行中的任务不允许删除）",
)
def delete_execution_task(task_id: int, db: Session = Depends(get_db)) -> Response:
    task = db.get(ExecutionTask, task_id)
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution task {task_id} not found",
        )
    if task.status == "running":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="任务正在执行中，请待执行完成后再删除",
        )
    db.delete(task)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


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


@router.post(
    "/api/tasks/{task_id}/ai-summary",
    response_model=AITaskSummaryResponse,
    summary="对整次任务的失败日志自动聚类并生成 AI 根因总结（自动落库缓存）",
)
def ai_summarize_execution_task(
    task_id: int,
    payload: AITaskSummaryRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> AITaskSummaryResponse:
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
    log_dicts = [ExecutionLogRead.model_validate(item).model_dump() for item in logs]
    clusters, cascade_suspected = cluster_failed_logs(log_dicts)
    if not clusters:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该次任务全部用例均通过，无需生成失败聚类总结",
        )

    req = payload or AITaskSummaryRequest()
    if task.ai_summary and not req.force_refresh:
        return AITaskSummaryResponse(
            task_id=task.id,
            cached=True,
            model=None,
            cascade_suspected=cascade_suspected,
            clusters=[FailureClusterRead(**c) for c in clusters],
            summary=task.ai_summary,
        )

    task_info = {
        "id": task.id,
        "total_count": task.total_count,
        "passed_count": task.passed_count,
        "failed_count": task.failed_count,
        "duration_ms": task.duration_ms,
    }
    try:
        summary, clusters, cascade_suspected, model_name = summarize_task_failures(
            task_info=task_info,
            logs=log_dicts,
            model=req.model.strip() if req.model else None,
        )
    except AIConfigError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except AIServiceError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    task.ai_summary = summary
    db.commit()

    return AITaskSummaryResponse(
        task_id=task.id,
        cached=False,
        model=model_name,
        cascade_suspected=cascade_suspected,
        clusters=[FailureClusterRead(**c) for c in clusters],
        summary=summary,
    )


@router.post(
    "/api/logs/{log_id}/ai-heal",
    response_model=AICaseHealResponse,
    summary="对单条失败日志生成结构化 AI 用例自愈补丁预览（不直接修改数据库）",
)
def ai_heal_failed_log(
    log_id: int,
    payload: AICaseHealRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> AICaseHealResponse:
    log = db.get(ExecutionLog, log_id)
    if not log:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution log {log_id} not found",
        )
    if log.status == "passed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该条用例已通过，无需自愈修复",
        )

    test_case = db.get(TestCase, log.case_id)
    if not test_case:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Associated test case {log.case_id} no longer exists",
        )

    endpoint_info = None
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

    current_case = {
        "id": test_case.id,
        "name": test_case.name,
        "category": test_case.category,
        "request_headers": test_case.request_headers or {},
        "request_params": test_case.request_params or {},
        "request_body": test_case.request_body or {},
        "extractors": test_case.extractors or [],
        "assertions": test_case.assertions or [],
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

    req = payload or AICaseHealRequest()
    try:
        patch, attempts, model_name = generate_case_heal_patch(
            log_context=log_context,
            current_case=current_case,
            endpoint_info=endpoint_info,
            model=req.model.strip() if req.model else None,
        )
    except AIConfigError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except AIServiceError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return AICaseHealResponse(
        log_id=log.id,
        case_id=test_case.id,
        case_name=test_case.name,
        model=model_name,
        attempts=attempts,
        patch=patch,
        current_case=current_case,
    )


@router.post(
    "/api/logs/{log_id}/apply-heal",
    response_model=ApplyCaseHealResponse,
    summary="人工确认后一键将 AI 自愈补丁应用至对应测试用例",
)
def apply_case_heal_patch(
    log_id: int,
    payload: ApplyCaseHealRequest,
    db: Session = Depends(get_db),
) -> ApplyCaseHealResponse:
    log = db.get(ExecutionLog, log_id)
    if not log:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution log {log_id} not found",
        )
    if not payload.patch.can_auto_heal:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该补丁标记为不可自动修复（疑似后端真实缺陷），拒绝修改测试用例",
        )

    test_case = db.get(TestCase, log.case_id)
    if not test_case:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Associated test case {log.case_id} no longer exists",
        )

    updated_fields: list[str] = []
    if payload.patch.patched_request_headers is not None:
        test_case.request_headers = payload.patch.patched_request_headers
        updated_fields.append("request_headers")
    if payload.patch.patched_request_params is not None:
        test_case.request_params = payload.patch.patched_request_params
        updated_fields.append("request_params")
    if payload.patch.patched_request_body is not None:
        test_case.request_body = payload.patch.patched_request_body
        updated_fields.append("request_body")
    if payload.patch.patched_extractors is not None:
        test_case.extractors = [ext.model_dump() for ext in payload.patch.patched_extractors]
        updated_fields.append("extractors")
    if payload.patch.patched_assertions is not None:
        test_case.assertions = [rule.model_dump() for rule in payload.patch.patched_assertions]
        updated_fields.append("assertions")

    db.commit()
    return ApplyCaseHealResponse(
        case_id=test_case.id,
        updated_fields=updated_fields,
        message=f"已成功将自愈补丁应用到用例「{test_case.name}」({', '.join(updated_fields)})",
    )
