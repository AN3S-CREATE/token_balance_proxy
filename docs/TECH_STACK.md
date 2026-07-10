# Tech Stack

- **Python 3.11+** — required for modern async syntax and typing features used throughout.
- **FastAPI** — routing, dependency injection (auth, rate limiting), automatic OpenAPI docs at `/docs` (admin-only in practice, but handy for local dev).
- **Uvicorn** — ASGI server. Single worker in production (see ARCHITECTURE.md); `--reload` in dev via docker-compose override.
- **httpx (async)** — all outbound calls to provider APIs, including streaming (`client.stream(...)`). No `requests`, no sync I/O on the hot path.
- **aiosqlite** — async SQLite driver. WAL mode enabled on connect. Single writer task; readers use their own connections.
- **Pydantic v2** — request/response models, settings validation. OpenAI-compatible schemas modeled explicitly rather than passed through as untyped dicts, so we catch shape drift early.
- **pydantic-settings** — typed `.env`/environment config loading.
- **structlog** — structured JSON logs, request-ID-bound context, a redaction processor for key-shaped fields.
- **Docker + docker-compose** — one-command deploy; non-root image user; healthcheck hitting `/health`.
- **pytest + pytest-asyncio + httpx.ASGITransport** — async-native tests against the app in-process, no real network calls for unit tests; a small marked "live" test suite hits a real backend when an API key is present in the environment.

## Explicitly not used in v1

- **Postgres / Redis / ClickHouse** — SQLite is the only datastore; see REQUIREMENTS.md non-goals.
- **Celery / background job frameworks** — the one background task (usage writer) is a plain `asyncio.Task` consuming a queue; no need for a job broker at this scale.
- **SQLAlchemy ORM** — hand-written SQL via aiosqlite keeps the query surface small and explicit; revisit only if the schema grows enough to justify migrations tooling (then consider `alembic` + a thin ORM).
