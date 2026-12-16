from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

HttpMethod = Literal["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"]


class EndpointCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=150, description="接口名称")
    method: HttpMethod = Field(..., description="HTTP 方法")
    path: str = Field(..., min_length=1, max_length=255, description="接口路径，如 /api/v1/login")
    headers_schema: dict[str, Any] = Field(default_factory=dict)
    params_schema: dict[str, Any] = Field(default_factory=dict)
    body_schema: Any = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list, description="接口分组标签（OpenAPI tags / Postman 目录）")
    description: str | None = None

    @field_validator("method", mode="before")
    @classmethod
    def normalize_method(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, value: Any) -> list[str]:
        if not value:
            return []
        if isinstance(value, list):
            seen: list[str] = []
            for item in value:
                tag = str(item or "").strip()
                if tag and tag not in seen:
                    seen.append(tag)
            return seen
        return []


class EndpointUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=150)
    method: HttpMethod | None = None
    path: str | None = Field(default=None, min_length=1, max_length=255)
    headers_schema: dict[str, Any] | None = None
    params_schema: dict[str, Any] | None = None
    body_schema: Any = None
    tags: list[str] | None = None
    description: str | None = None

    @field_validator("method", mode="before")
    @classmethod
    def normalize_method(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class EndpointRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    method: str
    path: str
    headers_schema: dict[str, Any]
    params_schema: dict[str, Any]
    body_schema: Any
    tags: list[str] = Field(default_factory=list)
    description: str | None
    case_count: int = 0

    @field_validator("tags", mode="before")
    @classmethod
    def coerce_tags(cls, value: Any) -> list[str]:
        return list(value) if isinstance(value, list) else []


class CurlImportRequest(BaseModel):
    curl_command: str = Field(..., min_length=4, description="待导入的 cURL 命令文本")
    name: str | None = Field(default=None, max_length=150, description="可选自定义接口名称")
    tags: list[str] = Field(default_factory=list, description="可选附加标签分组")
    create_case: bool = Field(default=True, description="是否同时生成一条可直接执行的正向用例")
    overwrite: bool = Field(default=False, description="同 method + path 已存在时是否覆盖更新")


class CurlImportResponse(BaseModel):
    endpoint: EndpointRead
    created_endpoint: bool
    created_case_id: int | None = None
    detected_base_url: str | None = None
    detected_body_type: str = "json"
    message: str


class EndpointBatchDelete(BaseModel):
    endpoint_ids: list[int] = Field(..., min_length=1, description="待批量删除的接口 ID 列表")


class EndpointBatchDeleteResponse(BaseModel):
    deleted_count: int
    deleted_cases_count: int = 0


class SwaggerImportRequest(BaseModel):
    spec: dict[str, Any] | None = Field(
        default=None,
        description="直接传入的 OpenAPI / Swagger / Postman JSON 对象",
    )
    raw_content: str | None = Field(
        default=None,
        description="原始 YAML 或 JSON 文本（支持 OpenAPI 3.x、Swagger 2.0、Postman Collection）",
    )
    spec_url: str | None = Field(
        default=None,
        description="远程 OpenAPI JSON/YAML 地址（如 http://127.0.0.1:8000/openapi.json）",
    )
    path_prefix: str | None = Field(
        default=None,
        description="可选路径前缀过滤（例如填 '/api/mock-target' 只导入靶场接口）",
    )
    overwrite: bool = Field(
        default=False,
        description="遇到同 method + path 的已存在接口时，True=覆盖更新，False=跳过",
    )
    convert_path_params: bool = Field(
        default=True,
        description="自动将路径中的单大括号 {id} 或 :id 转为引擎变量占位符 {{id}}",
    )
    include_server_base_path: bool = Field(
        default=True,
        description="自动拼接文档 servers[0].url 或 basePath 基础路径前缀（如 /api）",
    )
    sync_project_description: bool = Field(
        default=True,
        description="若文档含 info.description 且当前项目描述为空，自动回填为项目级 AI 规范",
    )

    @model_validator(mode="after")
    def check_spec_or_url(self) -> "SwaggerImportRequest":
        if self.spec is None and not (self.raw_content and self.raw_content.strip()) and not self.spec_url:
            raise ValueError("Must provide one of 'spec', 'raw_content', or 'spec_url'")
        return self


class SwaggerImportResponse(BaseModel):
    detected_format: str = "openapi"
    project_description_synced: bool = False
    created_count: int
    updated_count: int
    skipped_count: int
    endpoints: list[EndpointRead]


class ImpactedCaseRead(BaseModel):
    case_id: int
    case_name: str
    category: str


class DiffFieldChange(BaseModel):
    area: str
    field: str
    change_type: Literal["added", "removed", "type_changed", "modified"]
    breaking: bool
    detail: str


class EndpointDiffAddedItem(BaseModel):
    name: str
    method: str
    path: str
    description: str | None = None


class EndpointDiffModifiedItem(BaseModel):
    endpoint_id: int
    name: str
    method: str
    path: str
    breaking: bool
    changes: list[DiffFieldChange]
    impacted_cases: list[ImpactedCaseRead] = Field(default_factory=list)


class EndpointDiffRemovedItem(BaseModel):
    endpoint_id: int
    name: str
    method: str
    path: str
    impacted_cases: list[ImpactedCaseRead] = Field(default_factory=list)


class SwaggerDiffSummary(BaseModel):
    added_count: int
    modified_count: int
    breaking_count: int
    removed_count: int
    unchanged_count: int
    impacted_case_count: int


class SwaggerDiffResponse(BaseModel):
    detected_format: str = "openapi"
    summary: SwaggerDiffSummary
    added: list[EndpointDiffAddedItem] = Field(default_factory=list)
    modified: list[EndpointDiffModifiedItem] = Field(default_factory=list)
    removed: list[EndpointDiffRemovedItem] = Field(default_factory=list)
