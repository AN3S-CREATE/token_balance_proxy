import time
import uuid
from contextlib import asynccontextmanager

import httpx
import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tokenbalancer.config import get_settings
from tokenbalancer.db import init_db
from tokenbalancer.key_store import KeyStore
from tokenbalancer.logging import configure_logging, get_logger
from tokenbalancer.routers import admin, health, openai_compat
from tokenbalancer.selection import KeySelector
from tokenbalancer.usage_writer import UsageWriter

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level)

    await init_db(settings.db_path)

    key_store = KeyStore(settings.db_path)
    await key_store.seed_from_settings(settings)

    usage_writer = UsageWriter(settings.db_path)
    usage_writer.start()

    http_client = httpx.AsyncClient(timeout=settings.request_timeout_seconds)

    app.state.http_client = http_client
    app.state.key_store = key_store
    app.state.usage_writer = usage_writer
    app.state.key_selector = KeySelector()

    configured_keys = await key_store.list_keys()
    logger.info(
        "startup",
        backend_keys_configured=len(configured_keys),
        backend_key_ids=[k.id for k in configured_keys],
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
