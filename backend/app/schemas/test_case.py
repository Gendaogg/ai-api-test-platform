from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CaseCategory = Literal["functional", "boundary", "security"]

AssertionType = Literal[
    "status_code",
    "jsonpath",
    "response_time",
    "header",
    "cookie",
    "json_schema",
]

AssertionOperator = Literal[
    "eq",
    "neq",
    "contains",
    "exists",
    "lt",
    "gt",
    "in",
    "regex",
    "length_eq",
    "length_gt",
    "length_lt",
    "schema",
]


def _is_placeholder_str(value: Any) -> bool:
    return isinstance(value, str) and "{{" in value and "}}" in value


class ExtractorRule(BaseModel):
    var_name: str = Field(..., min_length=1, description="提取后写入上下文的变量名")
    source: Literal["body", "header", "cookie", "status_code"] = Field(
        ..., description="提取来源"
    )
    expression: str = Field(default="", description="JSONPath 表达式、Header 名或 Cookie 名")


class AssertionRule(BaseModel):
    type: AssertionType = Field(..., description="断言维度")
    operator: AssertionOperator = Field(..., description="比较操作符")
    expression: str | None = Field(
        default=None,
        description="jsonpath/header/cookie 必填；json_schema 可选（留空校验整个响应体）",
    )
    expected: Any = Field(default=None, description="期望值")

    @model_validator(mode="after")
    def validate_rule_semantics(self) -> "AssertionRule":
        if self.type in ("jsonpath", "header", "cookie"):
            if not self.expression or not self.expression.strip():
                raise ValueError(f"Assertion type '{self.type}' requires a non-empty expression")

        if self.type == "json_schema" and self.operator not in ("schema", "eq"):
            raise ValueError("Assertion type 'json_schema' must use operator 'schema'")

        if not _is_placeholder_str(self.expected):
            if self.type == "json_schema" or self.operator == "schema":
                if not isinstance(self.expected, dict):
                    raise ValueError("JSON Schema assertion requires 'expected' to be a JSON object")
            elif self.operator == "in":
                if not isinstance(self.expected, list) or len(self.expected) == 0:
                    raise ValueError("Operator 'in' requires 'expected' to be a non-empty list")
            elif self.operator == "regex":
                if not isinstance(self.expected, str) or not self.expected.strip():
                    raise ValueError("Operator 'regex' requires 'expected' to be a non-empty regex string")
            elif self.operator in ("length_eq", "length_gt", "length_lt"):
                if isinstance(self.expected, bool) or not isinstance(self.expected, int) or self.expected < 0:
                    raise ValueError(
                        f"Operator '{self.operator}' requires 'expected' to be a non-negative integer"
                    )

        return self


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


class LineageNodeRead(BaseModel):
    case_id: int
    case_name: str
    order_index: int
    produced_vars: list[str]
    consumed_vars: list[str]


class LineageEdgeRead(BaseModel):
    from_case_id: int | None
    from_label: str
    to_case_id: int
    to_case_name: str
    var_name: str
    status: Literal["ok", "order_violation"]


class LineageIssueRead(BaseModel):
    severity: Literal["error", "warning"]
    issue_type: Literal["missing_producer", "order_violation", "cycle"]
    case_id: int
    case_name: str
    var_name: str
    producer_case_id: int | None = None
    producer_case_name: str | None = None
    message: str


class TopologicalOrderItem(BaseModel):
    case_id: int
    case_name: str
    old_order_index: int
    suggested_order_index: int


class LineageReportRead(BaseModel):
    env_var_names: list[str]
    total_cases: int
    issue_count: int
    has_cycle: bool
    needs_reorder: bool
    nodes: list[LineageNodeRead]
    edges: list[LineageEdgeRead]
    issues: list[LineageIssueRead]
    suggested_order: list[TopologicalOrderItem]


class ApplyTopologicalOrderRequest(BaseModel):
    env_id: int | None = Field(default=None, description="可选指定环境 ID，默认聚合项目全部环境变量名")
    suite_id: int | None = Field(default=None, description="可选指定套件 ID；传入时仅更新套件内顺序")


class ApplyTopologicalOrderResponse(BaseModel):
    updated_count: int
    has_cycle: bool
    suggested_order: list[TopologicalOrderItem]
