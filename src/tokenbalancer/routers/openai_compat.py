import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from tokenbalancer.adapters.errors import UpstreamError
from tokenbalancer.adapters.openai_compatible import OpenAICompatibleAdapter
from tokenbalancer.key_store import BackendKey, KeyStore
from tokenbalancer.logging import get_logger
from tokenbalancer.schemas import ChatCompletionRequest, ErrorDetail, ErrorResponse
from tokenbalancer.selection import DEFAULT_COOLDOWN_SECONDS, KeySelector
from tokenbalancer.usage_writer import UsageEvent, UsageWriter

router = APIRouter(prefix="/v1", tags=["openai-compatible"])
logger = get_logger(__name__)

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
MAX_ATTEMPTS_CAP = 5


async def require_bearer_token(authorization: str | None = Header(default=None)) -> str:
    """Phase 1: any bearer token is accepted — this only confirms the client is
    talking to the proxy correctly. Virtual-key issuance and validation land in Phase 3."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return authorization.removeprefix("Bearer ").removeprefix("bearer ")


def _error_response(error: UpstreamError, request_id: str) -> JSONResponse:
    body = ErrorResponse(
        error=ErrorDetail(
            message=error.message,
            type=error.error_type,
            code=error.code,
            retry_after=error.retry_after,
        )
    )
    return JSONResponse(
        status_code=error.status_code,
        content=body.model_dump(exclude_none=True),
        headers={"X-Request-ID": request_id},
    )


def _no_keys_error() -> UpstreamError:
    return UpstreamError(
        "no backend keys configured — add one via the admin API or TOKENBALANCER_BACKEND_API_KEY",
        status_code=503,
        error_type="no_keys_available",
        code="no_backend_keys",
    )


def _all_exhausted_error(retry_after: int) -> UpstreamError:
    return UpstreamError(
        "all backend keys are rate-limited or unavailable",
        status_code=429,
        error_type="rate_limit_error",
        code="all_keys_exhausted",
        retry_after=retry_after,
    )


def _adapter_for(key: BackendKey, client: httpx.AsyncClient) -> OpenAICompatibleAdapter:
    return OpenAICompatibleAdapter(base_url=key.base_url, api_key=key.api_key, client=client)


@router.get("/models")
async def list_models(request: Request, _token: str = Depends(require_bearer_token)) -> JSONResponse:
    key_store: KeyStore = request.app.state.key_store
    client: httpx.AsyncClient = request.app.state.http_client
    request_id = request.state.request_id

    keys = await key_store.list_keys(enabled_only=True)
    seen_ids: set[str] = set()
    models: list[dict] = []
    for key in keys:
        try:
            for model in await _adapter_for(key, client).list_models():
                if model.get("id") not in seen_ids:
                    seen_ids.add(model.get("id"))
                    models.append(model)
        except UpstreamError as exc:
            logger.warning(
                "upstream_error", reason="list_models_failed", backend_key_id=key.id, status_code=exc.status_code
            )

    return JSONResponse(content={"object": "list", "data": models}, headers={"X-Request-ID": request_id})


@router.post("/chat/completions")
async def chat_completions(
    request: Request, body: ChatCompletionRequest, _token: str = Depends(require_bearer_token)
):
    key_store: KeyStore = request.app.state.key_store
    client: httpx.AsyncClient = request.app.state.http_client
    selector: KeySelector = request.app.state.key_selector
    usage_writer: UsageWriter = request.app.state.usage_writer
    request_id = request.state.request_id
    payload = body.model_dump(exclude_none=True)

    candidates = await key_store.list_keys(enabled_only=True)
    if not candidates:
        return _error_response(_no_keys_error(), request_id)

    max_attempts = min(len(candidates), MAX_ATTEMPTS_CAP)

    if body.stream:
        return await _chat_completions_stream(
            candidates, payload, max_attempts, client, selector, usage_writer, request_id
        )
    return await _chat_completions_sync(candidates, payload, max_attempts, client, selector, usage_writer, request_id)


async def _chat_completions_sync(
    candidates: list[BackendKey],
    payload: dict,
    max_attempts: int,
    client: httpx.AsyncClient,
    selector: KeySelector,
    usage_writer: UsageWriter,
    request_id: str,
) -> JSONResponse:
    last_error: UpstreamError | None = None

    for _ in range(max_attempts):
        key = selector.pick(candidates)
        if key is None:
            break

        selector.start_request(key.id)
        try:
            result = await _adapter_for(key, client).chat_completion(payload)
        except UpstreamError as exc:
            selector.finish_request(key.id)
            usage_writer.record(UsageEvent(backend_key_id=key.id, success=False))
            logger.warning(
                "upstream_error", reason="chat_completion_failed", backend_key_id=key.id, status_code=exc.status_code
            )
            last_error = exc
            if exc.status_code in RETRYABLE_STATUS_CODES:
                selector.cooldown(key.id, exc.retry_after or DEFAULT_COOLDOWN_SECONDS)
                continue
            return _error_response(exc, request_id)

        selector.finish_request(key.id)
        usage = result.get("usage") or {}
        usage_writer.record(
            UsageEvent(
                backend_key_id=key.id,
                success=True,
                tokens_in=usage.get("prompt_tokens"),
                tokens_out=usage.get("completion_tokens"),
            )
        )
        return JSONResponse(content=result, headers={"X-Request-ID": request_id})

    if last_error is not None:
        return _error_response(last_error, request_id)
    return _error_response(_all_exhausted_error(selector.soonest_available_in(candidates)), request_id)


async def _chat_completions_stream(
    candidates: list[BackendKey],
    payload: dict,
    max_attempts: int,
    client: httpx.AsyncClient,
    selector: KeySelector,
    usage_writer: UsageWriter,
    request_id: str,
) -> StreamingResponse | JSONResponse:
    last_error: UpstreamError | None = None

    for _ in range(max_attempts):
        key = selector.pick(candidates)
        if key is None:
            break

        selector.start_request(key.id)
        stream_iter = _adapter_for(key, client).chat_completion_stream(payload)
        try:
            first_chunk = await stream_iter.__anext__()
        except StopAsyncIteration:
            first_chunk = None
        except UpstreamError as exc:
            selector.finish_request(key.id)
            usage_writer.record(UsageEvent(backend_key_id=key.id, success=False))
            logger.warning(
                "upstream_error", reason="stream_start_failed", backend_key_id=key.id, status_code=exc.status_code
            )
            last_error = exc
            if exc.status_code in RETRYABLE_STATUS_CODES:
                selector.cooldown(key.id, exc.retry_after or DEFAULT_COOLDOWN_SECONDS)
                continue
            return _error_response(exc, request_id)

        # Streaming has started against this key: no more retries from here.
        # A failure now terminates the client's stream rather than being retried,
        # so we never risk double-billing or duplicate partial output.
        usage_writer.record(UsageEvent(backend_key_id=key.id, success=True))

        async def forward(key_id=key.id, first=first_chunk, rest=stream_iter):
            try:
                if first is not None:
                    yield first
                async for chunk in rest:
                    yield chunk
            except UpstreamError:
                logger.warning("upstream_error", reason="stream_interrupted", backend_key_id=key_id)
            finally:
                selector.finish_request(key_id)

        return StreamingResponse(forward(), media_type="text/event-stream", headers={"X-Request-ID": request_id})

    if last_error is not None:
        return _error_response(last_error, request_id)
    return _error_response(_all_exhausted_error(selector.soonest_available_in(candidates)), request_id)
