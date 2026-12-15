from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, description="项目名称（唯一）")
    description: str | None = Field(default=None, description="项目描述")


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None


class ProjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str | None
    created_at: datetime


class DemoInitResponse(BaseModel):
    project: ProjectRead
    env_id: int
    endpoint_count: int
    case_count: int
    suite_id: int
    reused_existing: bool = False
    message: str
