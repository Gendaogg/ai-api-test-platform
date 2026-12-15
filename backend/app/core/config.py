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

    # 8.3 JWT 鉴权、限流与 SSRF 防护（均从 .env 读取，严禁硬编码密钥）
    auth_enabled: bool = False
    auth_guest_demo_enabled: bool = True
    allow_public_register: bool = True
    jwt_secret_key: str = ""
    jwt_expire_minutes: int = 720
    ai_rate_limit_per_minute: int = 30
    guest_ai_rate_limit_per_minute: int = 5
    ssrf_block_cloud_metadata: bool = True
    ssrf_block_private_ips: bool = False
    ssrf_allowed_hosts: str = "127.0.0.1,localhost"

    # 8.1 轻量定时巡检开关
    scheduler_enabled: bool = True

    # 可选额外允许的 CORS 来源（逗号分隔，例如 https://apitest.gendaogg.xyz）
    cors_origins: str = ""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()