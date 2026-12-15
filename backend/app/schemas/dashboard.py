from typing import Any

from pydantic import BaseModel, Field


class DashboardOverview(BaseModel):
    total_endpoints: int
    covered_endpoints: int
    endpoint_coverage_rate: float
    security_covered_endpoints: int
    total_cases: int
    ai_generated_cases: int
    ai_case_ratio: float
    category_counts: dict[str, int]
    recent_tasks_count: int
    overall_pass_rate: float
    avg_response_time_ms: int


class DailyTrendPoint(BaseModel):
    date: str
    task_count: int
    passed_count: int
    failed_count: int
    pass_rate: float
    avg_duration_ms: int


class SlowEndpointItem(BaseModel):
    endpoint_id: int
    method: str
    path: str
    name: str
    sample_count: int
    avg_ms: int
    p95_ms: int
    max_ms: int
    fail_rate: float


class UncoveredEndpointItem(BaseModel):
    endpoint_id: int
    method: str
    path: str
    name: str


class ProjectDashboardRead(BaseModel):
    project_id: int
    days: int
    overview: DashboardOverview
    daily_trend: list[DailyTrendPoint] = Field(default_factory=list)
    slow_endpoints: list[SlowEndpointItem] = Field(default_factory=list)
    uncovered_endpoints: list[UncoveredEndpointItem] = Field(default_factory=list)


class TaskDiffCaseItem(BaseModel):
    case_id: int
    case_name: str
    base_status: str | None
    target_status: str | None
    base_time_ms: int | None
    target_time_ms: int | None
    time_delta_ms: int | None = None
    target_response_status: int | None = None
    target_error: str | None = None


class TaskDiffSummary(BaseModel):
    base_task_id: int
    target_task_id: int
    base_pass_rate: float
    target_pass_rate: float
    pass_rate_delta: float
    base_duration_ms: int
    target_duration_ms: int
    duration_delta_ms: int
    new_failure_count: int
    fixed_count: int
    persistent_failure_count: int
    latency_regression_count: int


class TaskDiffResponse(BaseModel):
    summary: TaskDiffSummary
    new_failures: list[TaskDiffCaseItem] = Field(default_factory=list)
    fixed_cases: list[TaskDiffCaseItem] = Field(default_factory=list)
    persistent_failures: list[TaskDiffCaseItem] = Field(default_factory=list)
    latency_regressions: list[TaskDiffCaseItem] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)
