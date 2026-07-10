from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Backend keys now live in SQLite (see key_store.py), managed through the
    admin API. The fields below are only used once, at first startup, to seed
    that table if it's empty — so a fresh `docker compose up` still works with
    nothing but a `.env` file. After the first run, edit keys via the admin
    API; changing these env vars won't touch already-seeded rows.
    """

    model_config = SettingsConfigDict(env_prefix="TOKENBALANCER_", env_file=".env", extra="ignore")

    log_level: str = "INFO"
    host: str = "0.0.0.0"
    port: int = 8000

    # Seed option 1: a JSON array of {id, provider, label, api_key, base_url}.
    backend_keys_json: str | None = None

    # Seed option 2 (Phase 1 compatibility): a single key from plain env vars.
    backend_provider: str = "openai"
    backend_api_key: str | None = None
    backend_base_url: str = "https://api.openai.com/v1"

    request_timeout_seconds: float = 60.0

    # Local Ollama is seeded automatically (as a zero-cost, keyless backend
    # key) on first run, same as the other seed options above. Ollama ships
    # its own OpenAI-compatible /v1 endpoint, so it needs no separate adapter
    # — just another OpenAICompatibleAdapter instance, routed to by the
    # "ollama/<model>" prefix (see routers/openai_compat.py).
    ollama_enabled: bool = True
    ollama_base_url: str = "http://host.docker.internal:11434/v1"

    admin_master_key: str | None = None

    db_path: str = "data/tokenbalancer.db"

    # One of selection.STRATEGIES: "least_loaded" (default), "round_robin",
    # or "weighted" (uses each backend key's `weight`, set via the admin API).
    # An unrecognized value logs a warning and falls back to "least_loaded"
    # rather than failing startup over a config typo.
    selection_strategy: str = "least_loaded"

    # Encrypts backend_keys.api_key at rest (see encryption.py). If unset, a
    # key is generated and persisted next to the database on first run — set
    # this explicitly for anything beyond local/dev use, since a key file
    # sitting next to its own database is a weaker guarantee than a secret
    # held elsewhere (a real secrets manager, a separate volume, etc.).
    encryption_key: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
