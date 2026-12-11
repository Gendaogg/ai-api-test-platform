from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.test_case import (
    AssertionRule,
    CaseCategory,
    ExtractorRule,
    TestCaseCreate,
)

REQUIRED_CATEGORIES = {"functional", "boundary", "security"}


class AIGeneratedCase(BaseModel):
    """大模型单条输出用例的结构化强校验模型。"""

    name: str = Field(..., min_length=1, max_length=150)
    category: CaseCategory
    order_index: int = Field(default=0, ge=0)
    request_headers: dict[str, Any] = Field(default_factory=dict)
    request_params: dict[str, Any] = Field(default_factory=dict)
    request_body: dict[str, Any] = Field(default_factory=dict)
    extractors: list[ExtractorRule] = Field(default_factory=list)
    assertions: list[AssertionRule] = Field(..., min_length=1)

    @field_validator("request_headers", "request_params", "request_body", mode="before")
    @classmethod
    def coerce_none_to_dict(cls, value: Any) -> Any:
        return {} if value is None else value

    @field_validator("extractors", mode="before")
    @classmethod
    def coerce_none_to_list(cls, value: Any) -> Any:
        return [] if value is None else value


class AIGeneratedCaseList(BaseModel):
    """大模型整批输出强校验模型：强制覆盖功能/边界/安全三类场景。"""

    cases: list[AIGeneratedCase] = Field(..., min_length=3, max_length=12)

    @model_validator(mode="after")
    def validate_category_coverage(self) -> "AIGeneratedCaseList":
        present = {c.category for c in self.cases}
        missing = REQUIRED_CATEGORIES - present
        if missing:
            raise ValueError(
                f"Generated cases must cover all categories {sorted(REQUIRED_CATEGORIES)}, "
                f"missing: {sorted(missing)}"
            )
        return self


class AIGenerateCasesRequest(BaseModel):
    count: int = Field(
        default=6,
        ge=5,
        le=8,
        description="期望生成的用例条数（5~8 条）",
    )
    extra_requirement: str | None = Field(
        default=None,
        max_length=500,
        description="可选的补充测试要求（例如强调某业务字段或鉴权规则）",
    )
    model: str | None = Field(
        default=None,
        max_length=100,
        description="可选指定本次使用的模型 ID（不传则使用 .env 中的 LLM_MODEL）",
    )


class AIGenerateCasesResponse(BaseModel):
    """返回给前端预览确认的结构化用例（不会直接落库）。"""

    endpoint_id: int
    project_id: int
    model: str
    attempts: int
    cases: list[TestCaseCreate]


class AIDiagnoseRequest(BaseModel):
    force_refresh: bool = Field(
        default=False,
        description="是否忽略已有缓存，强制重新调用大模型诊断",
    )
    model: str | None = Field(
        default=None,
        max_length=100,
        description="可选指定本次诊断使用的模型 ID（不传则使用 .env 中的 LLM_MODEL）",
    )


class AIDiagnoseResponse(BaseModel):
    log_id: int
    case_name: str
    status: str
    cached: bool
    model: str | None = None
    diagnosis: str


class AIConfigRead(BaseModel):
    """脱敏后的当前 AI 接入配置，供前端展示与模型切换。"""

    base_url: str
    default_model: str
    available_models: list[str]
    api_key_configured: bool
    api_key_masked: str
