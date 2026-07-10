from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Phase 1 config: a single hardcoded backend key, loaded from environment.

    Phase 2 replaces backend_* fields with a proper multi-key store (SQLite +
    admin API); they stay here for now so the passthrough proxy has something
    real to call.
    """

    model_config = SettingsConfigDict(env_prefix="TOKENBALANCER_", env_file=".env", extra="ignore")

    log_level: str = "INFO"
    host: str = "0.0.0.0"
    port: int = 8000

    backend_provider: str = "openai"
    backend_api_key: str | None = None
    backend_base_url: str = "https://api.openai.com/v1"
    request_timeout_seconds: float = 60.0

    admin_master_key: str | None = None

    db_path: str = "data/tokenbalancer.db"


@lru_cache
def get_settings() -> Settings:
    return Settings()
