from datetime import datetime
from typing import Literal

from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

AlertChannel = Literal["none", "feishu", "dingtalk", "webhook"]


def _validate_crontab(expr: str) -> str:
    cleaned = (expr or "").strip()
    try:
        CronTrigger.from_crontab(cleaned)
    except ValueError as exc:
        raise ValueError(f"非法 5 段 Cron 表达式 '{cleaned}'（格式：分 时 日 月 周）：{exc}") from exc
    return cleaned


class ScheduledJobCreate(BaseModel):
    env_id: int = Field(..., description="执行环境 ID")
    suite_id: int | None = Field(default=None, description="可选指定测试套件 ID（留空则全量回归）")
    name: str = Field(..., min_length=1, max_length=120, description="定时巡检任务名")
    cron_expr: str = Field(
        ...,
        min_length=5,
        max_length=100,
        description="标准 5 段 Cron 表达式，例如 '*/30 * * * *' 或 '0 9 * * *'",
    )
    enabled: bool = True
    alert_channel: AlertChannel = "none"
    alert_webhook_url: str | None = Field(default=None, max_length=500)
    alert_on_failure_only: bool = True
    pass_rate_threshold: int = Field(default=100, ge=1, le=100)

    @field_validator("cron_expr")
    @classmethod
    def check_cron(cls, value: str) -> str:
        return _validate_crontab(value)

    @model_validator(mode="after")
    def check_alert_webhook(self) -> "ScheduledJobCreate":
        if self.alert_channel != "none" and not (self.alert_webhook_url and self.alert_webhook_url.strip()):
            raise ValueError(f"启用 {self.alert_channel} 告警通道时必须填写 alert_webhook_url")
        return self


class ScheduledJobUpdate(BaseModel):
    env_id: int | None = None
    suite_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    cron_expr: str | None = Field(default=None, min_length=5, max_length=100)
    enabled: bool | None = None
    alert_channel: AlertChannel | None = None
    alert_webhook_url: str | None = Field(default=None, max_length=500)
    alert_on_failure_only: bool | None = None
    pass_rate_threshold: int | None = Field(default=None, ge=1, le=100)

    @field_validator("cron_expr")
    @classmethod
    def check_cron(cls, value: str | None) -> str | None:
        return _validate_crontab(value) if value is not None else None


class ScheduledJobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    env_id: int
    suite_id: int | None
    name: str
    cron_expr: str
    enabled: bool
    alert_channel: str
    alert_webhook_url: str | None
    alert_on_failure_only: bool
    pass_rate_threshold: int
    last_run_at: datetime | None
    last_task_id: int | None
    last_status: str | None
    created_at: datetime
    next_run_at: datetime | None = None


class ScheduleTriggerResponse(BaseModel):
    job_id: int
    message: str


class TestAlertResponse(BaseModel):
    sent: bool
    status_code: int | None = None
    error: str | None = None
