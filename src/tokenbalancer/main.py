import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import structlog
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from tokenbalancer.config import get_settings
from tokenbalancer.db import init_db
from tokenbalancer.encryption import load_or_create_fernet
from tokenbalancer.key_store import KeyStore
from tokenbalancer.logging import configure_logging, get_logger
from tokenbalancer.rate_limiter import RateLimiter
from tokenbalancer.routers import admin, health, openai_compat
from tokenbalancer.schemas import ErrorDetail, ErrorResponse
from tokenbalancer.selection import KeySelector, resolve_strategy
from tokenbalancer.usage_writer import UsageWriter
from tokenbalancer.virtual_key_store import VirtualKeyStore

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level)

    await init_db(settings.db_path)

    key_file_path = str(Path(settings.db_path).parent / "encryption.key")
    fernet = load_or_create_fernet(settings.encryption_key, key_file_path)

    key_store = KeyStore(settings.db_path, fernet)
    await key_store.seed_from_settings(settings)

    virtual_key_store = VirtualKeyStore(settings.db_path)
    await virtual_key_store.load_cache()

    usage_writer = UsageWriter(settings.db_path)
    usage_writer.start()

    http_client = httpx.AsyncClient(timeout=settings.request_timeout_seconds)

    app.state.http_client = http_client
    app.state.key_store = key_store
    app.state.virtual_key_store = virtual_key_store
    app.state.usage_writer = usage_writer
    app.state.key_selector = KeySelector(strategy=resolve_strategy(settings.selection_strategy))
    app.state.rate_limiter = RateLimiter()

    configured_keys = await key_store.list_keys()
    configured_virtual_keys = await virtual_key_store.list_keys()
    logger.info(
        "startup",
        backend_keys_configured=len(configured_keys),
        backend_key_ids=[k.id for k in configured_keys],
        virtual_keys_configured=len(configured_virtual_keys),
        selection_strategy=settings.selection_strategy,
    )

    yield

    await usage_writer.stop()
    await http_client.aclose()
    logger.info("shutdown")


def create_app() -> FastAPI:
    app = FastAPI(title="TokenBalancer Proxy", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def request_id_and_logging(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = request_id
        start = time.perf_counter()

        with structlog.contextvars.bound_contextvars(request_id=request_id):
            logger.info("request_started", method=request.method, path=request.url.path)
            try:
                response = await call_next(request)
            except Exception:
                logger.exception("request_failed", method=request.method, path=request.url.path)
                raise
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            response.headers["X-Request-ID"] = request_id
            logger.info(
                "request_finished",
                method=request.method,
                path=request.url.path,
                status_code=response.status_code,
                duration_ms=duration_ms,
            )
            return response

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        """Auth/rate-limit failures (401/429) raised via HTTPException still need the
        same OpenAI-shaped envelope as everything else — FastAPI's default is
        {"detail": ...}, which would break clients expecting a drop-in-compatible API."""
        request_id = getattr(request.state, "request_id", "unknown")
        retry_after = None
        if exc.headers and "Retry-After" in exc.headers:
            try:
                retry_after = int(exc.headers["Retry-After"])
            except ValueError:
                retry_after = None

        if exc.status_code == 401:
            error_type = "authentication_error"
        elif exc.status_code == 429:
            error_type = "rate_limit_error"
        else:
            error_type = "invalid_request_error"

        body = ErrorResponse(
            error=ErrorDetail(message=str(exc.detail), type=error_type, retry_after=retry_after)
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=body.model_dump(exclude_none=True),
            headers={"X-Request-ID": request_id},
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        request_id = getattr(request.state, "request_id", "unknown")
        logger.exception("unhandled_exception", request_id=request_id)
        return JSONResponse(
            status_code=500,
            content={"error": {"message": "internal proxy error", "type": "internal_error"}},
            headers={"X-Request-ID": request_id},
        )

    app.include_router(health.router)
    app.include_router(openai_compat.router)
    app.include_router(admin.router)

    return app


app = create_app()
