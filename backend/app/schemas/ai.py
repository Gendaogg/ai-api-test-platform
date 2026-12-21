from typing import Any, Literal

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
    path_params: dict[str, Any] = Field(default_factory=dict)
    request_params: dict[str, Any] = Field(default_factory=dict)
    request_body: Any = Field(default_factory=dict)
    extractors: list[ExtractorRule] = Field(default_factory=list)
    assertions: list[AssertionRule] = Field(..., min_length=1)

    @field_validator("request_headers", "path_params", "request_params", "request_body", mode="before")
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


class EndpointProbeRequest(BaseModel):
    env_id: int = Field(..., description="试跑使用的环境 ID")
    headers: dict[str, Any] | None = Field(
        default=None, description="可选覆盖试跑请求头（支持 {{var}} 占位符）"
    )
    params: dict[str, Any] | None = Field(
        default=None, description="可选覆盖试跑 Query 参数"
    )
    body: Any = Field(
        default=None, description="可选覆盖试跑请求体（支持 JSON 对象/数组）"
    )


class EndpointProbeResponse(BaseModel):
    ok: bool
    request_url: str
    status_code: int | None = None
    response_time_ms: int = 0
    content_type: str = ""
    body_is_json: bool = False
    response_body_sample: Any = None
    set_cookie_names: list[str] = Field(default_factory=list)
    error: str | None = None


class AIGenerateCasesRequest(BaseModel):
    count: int = Field(
        default=6,
        ge=3,
        le=8,
        description="期望生成的用例条数（3~8 条）",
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
    probe_env_id: int | None = Field(
        default=None,
        description="可选：指定环境 ID，在未传 probe_sample 时自动发 1 次试探请求",
    )
    probe_headers: dict[str, Any] = Field(
        default_factory=dict,
        description="可选：自动探针附加请求头",
    )
    probe_sample: dict[str, Any] | None = Field(
        default=None,
        description="可选：前端手动试跑已确认的真实响应样本（传入后不再重复发请求）",
    )
    extra_produced_vars: list[str] = Field(
        default_factory=list,
        description="可选：本批前面刚生成的未入库用例已产出的变量名列表（跨接口契约对齐）",
    )
    batch_session_id: str | None = Field(
        default=None,
        max_length=64,
        description="可选：批量白盒接力会话 ID（真实提取变量仅驻留服务端内存，不经过前端与大模型）",
    )
    auto_probe: bool = Field(
        default=False,
        description="是否启用白盒链式接力试跑（结合 probe_env_id 与 batch_session_id 自动采样并回填提取变量）",
    )
    skip_destructive_probe: bool = Field(
        default=True,
        description="白盒接力试跑时默认跳过 DELETE / logout 类接口，防止误删存量数据或注销会话",
    )


class AIGenerateCasesResponse(BaseModel):
    """返回给前端预览确认的结构化用例（不会直接落库）。"""

    endpoint_id: int
    project_id: int
    model: str
    attempts: int
    probe_summary: dict[str, Any] | None = None
    batch_session_id: str | None = None
    extracted_relay_var_names: list[str] = Field(default_factory=list)
    extractor_warnings: list[str] = Field(default_factory=list)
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
    models_source: Literal["remote", "cache", "env_fallback"] = "env_fallback"
    models_fetch_error: str | None = None


class FailureClusterRead(BaseModel):
    """按错误特征自动聚类的失败分组。"""

    fingerprint: str
    label: str
    count: int
    case_names: list[str]
    log_ids: list[int]
    sample_error: str


class AITaskSummaryRequest(BaseModel):
    force_refresh: bool = Field(default=False, description="是否忽略缓存强制重新生成任务总结")
    model: str | None = Field(default=None, max_length=100, description="可选指定本次使用的模型 ID")


class AITaskSummaryResponse(BaseModel):
    task_id: int
    cached: bool
    model: str | None = None
    cascade_suspected: bool = False
    clusters: list[FailureClusterRead] = Field(default_factory=list)
    summary: str


class AICaseHealPatch(BaseModel):
    """AI 结构化自愈补丁模型（强校验 + 严禁通过断言 5xx 掩盖后端 Bug）。"""

    can_auto_heal: bool = Field(
        ...,
        description="仅当失败源于用例参数/断言过时或字段契约变动时为 true；若属于后端 5xx 故障或真实业务 Bug 必须为 false",
    )
    reason: str = Field(..., min_length=1, max_length=1000, description="为何建议或不建议修改用例")
    patched_request_headers: dict[str, Any] | None = None
    patched_request_params: dict[str, Any] | None = None
    patched_request_body: Any = None
    patched_extractors: list[ExtractorRule] | None = None
    patched_assertions: list[AssertionRule] | None = None

    @model_validator(mode="after")
    def validate_heal_patch(self) -> "AICaseHealPatch":
        if self.can_auto_heal:
            has_patch = any(
                val is not None
                for val in (
                    self.patched_request_headers,
                    self.patched_request_params,
                    self.patched_request_body,
                    self.patched_extractors,
                    self.patched_assertions,
                )
            )
            if not has_patch:
                raise ValueError(
                    "When can_auto_heal is true, at least one patched_* field must be provided"
                )
            if self.patched_assertions is not None:
                if len(self.patched_assertions) == 0:
                    raise ValueError("patched_assertions cannot be empty")
                # 防骗绿红线：禁止 AI 把状态码断言改成 5xx 来掩盖服务端崩溃
                for rule in self.patched_assertions:
                    if (
                        rule.type == "status_code"
                        and rule.operator == "eq"
                        and isinstance(rule.expected, int)
                        and not isinstance(rule.expected, bool)
                        and rule.expected >= 500
                    ):
                        raise ValueError(
                            "Refusing to heal assertion to expect HTTP 5xx; server errors must be reported as bugs (set can_auto_heal=false)"
                        )
        return self


class AICaseHealRequest(BaseModel):
    model: str | None = Field(default=None, max_length=100, description="可选指定本次使用的模型 ID")


class AICaseHealResponse(BaseModel):
    log_id: int
    case_id: int
    case_name: str
    model: str
    attempts: int
    patch: AICaseHealPatch
    current_case: dict[str, Any]


class ApplyCaseHealRequest(BaseModel):
    patch: AICaseHealPatch


class ApplyCaseHealResponse(BaseModel):
    case_id: int
    updated_fields: list[str]
    message: str
