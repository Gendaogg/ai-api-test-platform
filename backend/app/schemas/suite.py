from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SuiteCaseItem(BaseModel):
    case_id: int = Field(..., description="关联测试用例 ID")
    order_index: int = Field(default=0, ge=0, description="套件内执行顺序")


class SuiteCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120, description="测试套件名称")
    description: str | None = Field(default=None, description="套件业务说明")
    variables: dict[str, Any] = Field(
        default_factory=dict, description="套件级变量（覆盖环境同名变量，套件间隔离）"
    )
    cases: list[SuiteCaseItem] = Field(default_factory=list, description="套件包含的有序用例列表")


class SuiteUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    variables: dict[str, Any] | None = None
    cases: list[SuiteCaseItem] | None = Field(
        default=None, description="传入时原子替换套件的有序用例列表"
    )


class SuiteCaseDetail(BaseModel):
    case_id: int
    order_index: int
    case_name: str
    category: str
    endpoint_id: int


class SuiteRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    description: str | None
    variables: dict[str, Any]
    created_at: datetime
    case_count: int = 0
    cases: list[SuiteCaseDetail] = Field(default_factory=list)


class SuiteRunRequest(BaseModel):
    project_id: int
    env_id: int
    suite_ids: list[int] = Field(..., min_length=1, description="待并发执行的套件 ID 列表")
    max_concurrency: int = Field(
        default=3,
        ge=1,
        le=8,
        description="最大套件并发数（套件内串行保依赖，套件间独立上下文并发提速）",
    )
