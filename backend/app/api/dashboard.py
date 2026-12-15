from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.dashboard import ProjectDashboardRead, TaskDiffResponse
from app.services.dashboard_service import compare_execution_tasks, get_project_dashboard

router = APIRouter(tags=["Dashboard & Diff"])


@router.get(
    "/api/projects/{project_id}/dashboard",
    response_model=ProjectDashboardRead,
    summary="查询项目质量效能大盘（覆盖率、近 N 天通过率趋势、慢接口 P95 排行与未覆盖接口）",
)
def read_project_dashboard(
    project_id: int,
    days: int = Query(default=14, ge=1, le=90, description="统计天数窗口（1~90 天）"),
    db: Session = Depends(get_db),
) -> ProjectDashboardRead:
    data = get_project_dashboard(project_id=project_id, days=days, db=db)
    return ProjectDashboardRead(**data)


@router.get(
    "/api/tasks/diff",
    response_model=TaskDiffResponse,
    summary="对比两次历史测试报告，高亮新增回归失败、已修复用例与耗时劣化",
)
def diff_execution_tasks(
    base_task_id: int = Query(..., description="基线任务 ID（旧报告）"),
    target_task_id: int = Query(..., description="目标任务 ID（新报告）"),
    db: Session = Depends(get_db),
) -> TaskDiffResponse:
    data = compare_execution_tasks(
        base_task_id=base_task_id,
        target_task_id=target_task_id,
        db=db,
    )
    return TaskDiffResponse(**data)
