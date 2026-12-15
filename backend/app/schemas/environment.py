from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class EnvironmentCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=50, description="环境名，如 dev / staging")
    base_url: str = Field(
        ..., min_length=1, max_length=255, description="基础地址，如 http://127.0.0.1:8000"
    )
    variables: dict[str, Any] = Field(
        default_factory=dict, description="环境级全局变量键值对"
    )
    default_headers: dict[str, Any] = Field(
        default_factory=dict, description="环境级默认请求头（可被单条用例覆盖）"
    )
    timeout_seconds: float = Field(
        default=10.0, ge=1.0, le=120.0, description="默认单请求超时时间（秒）"
    )
    verify_ssl: bool = Field(
        default=True, description="是否校验 HTTPS SSL 证书（内网自签名可关闭）"
    )


class EnvironmentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    base_url: str | None = Field(default=None, min_length=1, max_length=255)
    variables: dict[str, Any] | None = None
    default_headers: dict[str, Any] | None = None
    timeout_seconds: float | None = Field(default=None, ge=1.0, le=120.0)
    verify_ssl: bool | None = None


class EnvironmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    base_url: str
    variables: dict[str, Any]
    default_headers: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: float = 10.0
    verify_ssl: bool = True
    masked_keys: list[str] = Field(
        default_factory=list,
        description="敏感变量键名列表（供前端默认掩码展示，viewer 角色在服务端强制脱敏）",
    )
