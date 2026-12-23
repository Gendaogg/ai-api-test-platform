from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TaskRunRequest(BaseModel):
    project_id: int
    env_id: int
    case_ids: list[int] | None = Field(
        default=None,
        description="待执行的用例 ID 列表；不传或为空时默认执行该项目全部用例",
    )


class WebhookTriggerRequest(BaseModel):
    env_id: int | None = Field(
        default=None,
        description="可选指定环境 ID；不传时默认使用该项目下第一个环境",
    )
    suite_ids: list[int] | None = Field(
        default=None,
        description="可选指定测试套件 ID 列表（如冒烟套件）；不传或为空时默认触发项目全量回归",
    )


class TaskTriggerResponse(BaseModel):
    task_id: int
    status: str
    total_count: int
    trigger_source: str
    message: str


class ExecutionLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: int
    case_id: int
    case_name: str
    status: str
    request_snapshot: dict[str, Any]
    response_status: int | None
    response_time_ms: int
    response_body: str | None
    extracted_vars: dict[str, Any]
    assertion_results: list[dict[str, Any]]
    error_message: str | None
    ai_diagnosis: str | None


class TaskRerunRequest(BaseModel):
    failed_only: bool = Field(
        default=False,
        description="是否仅重跑该次任务中失败/异常的用例（False 为重跑该任务全部原用例）",
    )
    env_id: int | None = Field(
        default=None,
        description="可选覆盖重跑环境 ID；不传则沿用原任务执行环境",
    )


class ExecutionTaskSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    env_id: int
    env_name: str | None = None
    status: str
    trigger_source: str
    total_count: int
    passed_count: int
    failed_count: int
    duration_ms: int
    created_at: datetime
    finished_at: datetime | None
    ai_summary: str | None = None


class ExecutionTaskDetail(ExecutionTaskSummary):
    logs: list[ExecutionLogRead] = Field(default_factory=list)
