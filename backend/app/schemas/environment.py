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


class EnvironmentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    base_url: str | None = Field(default=None, min_length=1, max_length=255)
    variables: dict[str, Any] | None = None


class EnvironmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    base_url: str
    variables: dict[str, Any]
