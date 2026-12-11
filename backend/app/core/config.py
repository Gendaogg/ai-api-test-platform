from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# 向上定位项目根目录：config.py -> core(0) -> app(1) -> backend(2) -> 项目根目录(3)
PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """全局配置，自动读取根目录 .env 或系统环境变量。"""

    # 不写默认密码，强制从 .env 读取；如果漏配，启动时会立刻报错提醒
    database_url: str

    # 以下配置到阶段 2/3 才会真正用到，先给空/默认值占位
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_available_models: str = ""
    webhook_token: str = ""
    log_level: str = "INFO"

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()