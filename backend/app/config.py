from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or defaults."""

    model_config = SettingsConfigDict(env_file=("../.env", ".env"), env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    app_secret_key: str = "dev-insecure-secret-key-change-before-production"
    app_database_url: str = "sqlite:///./data/app.db"
    storage_dir: str = "./data/uploads"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    max_upload_size_mb: int = 25
    max_result_rows: int = 1000
    preview_row_limit: int = 50
    query_timeout_ms: int = 10000
    file_retention_days: int = 30
    history_retention_days: int = 90

    use_celery: bool = False
    auth_required: bool = False
    jwt_exp_minutes: int = 1440
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/0"

    llm_provider: str = "none"  # none | gemini | openai
    gemini_api_key: str = ""
    openai_api_key: str = ""
    llm_model: str = ""

    @property
    def storage_path(self) -> Path:
        path = Path(self.storage_dir).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip().rstrip("/") for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
