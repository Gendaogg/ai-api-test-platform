from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

CaseCategory = Literal["functional", "boundary", "security"]


class ExtractorRule(BaseModel):
    var_name: str = Field(..., min_length=1, description="提取后写入上下文的变量名")
    source: Literal["body", "header", "cookie", "status_code"] = Field(
        ..., description="提取来源"
    )
    expression: str = Field(default="", description="JSONPath 表达式、Header 名或 Cookie 名")


class AssertionRule(BaseModel):
    type: Literal["status_code", "jsonpath", "response_time"] = Field(
        ..., description="断言维度"
    )
    operator: Literal["eq", "neq", "contains", "exists", "lt", "gt"] = Field(
        ..., description="比较操作符"
    )
    expression: str | None = Field(default=None, description="jsonpath 类型必填")
    expected: Any = Field(default=None, description="期望值")


class TestCaseCreate(BaseModel):
    project_id: int
    endpoint_id: int
    name: str = Field(..., min_length=1, max_length=150)
    category: CaseCategory = "functional"
    order_index: int = 0
    request_headers: dict[str, Any] = Field(default_factory=dict)
    request_params: dict[str, Any] = Field(default_factory=dict)
    request_body: dict[str, Any] = Field(default_factory=dict)
    extractors: list[ExtractorRule] = Field(default_factory=list)
    assertions: list[AssertionRule] = Field(default_factory=list)
    is_ai_generated: bool = False


class TestCaseBatchCreate(BaseModel):
    cases: list[TestCaseCreate] = Field(..., min_length=1, description="待批量入库的用例列表")


class TestCaseBatchDelete(BaseModel):
    case_ids: list[int] = Field(..., min_length=1, description="待批量删除的用例 ID 列表")


class TestCaseBatchDeleteResponse(BaseModel):
    deleted_count: int


class TestCaseUpdate(BaseModel):
    endpoint_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=150)
    category: CaseCategory | None = None
    order_index: int | None = None
    request_headers: dict[str, Any] | None = None
    request_params: dict[str, Any] | None = None
    request_body: dict[str, Any] | None = None
    extractors: list[ExtractorRule] | None = None
    assertions: list[AssertionRule] | None = None
    is_ai_generated: bool | None = None


class TestCaseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    endpoint_id: int
    name: str
    category: str
    order_index: int
    request_headers: dict[str, Any]
    request_params: dict[str, Any]
    request_body: dict[str, Any]
    extractors: list[dict[str, Any]]
    assertions: list[dict[str, Any]]
    is_ai_generated: bool
