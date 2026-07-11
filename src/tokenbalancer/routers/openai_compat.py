import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from tokenbalancer.adapters.errors import UpstreamError
from tokenbalancer.adapters.openai_compatible import OpenAICompatibleAdapter
from tokenbalancer.audit import AuditEvent
from tokenbalancer.key_store import BackendKey, KeyStore
from tokenbalancer.logging import get_logger
from tokenbalancer.rate_limiter import RateLimiter
from tokenbalancer.schemas import ChatCompletionRequest, ErrorDetail, ErrorResponse
from tokenbalancer.selection import DEFAULT_COOLDOWN_SECONDS, KeySelector
from tokenbalancer.usage_writer import BackendUsageEvent, UsageWriter, VirtualKeyUsageEvent
from tokenbalancer.virtual_key_store import VirtualKey, VirtualKeyStore

router = APIRouter(prefix="/v1", tags=["openai-compatible"])
logger = get_logger(__name__)

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
MAX_ATTEMPTS_CAP = 5
OLLAMA_PREFIX = "ollama/"


def _split_model(model: str) -> tuple[bool, str]:
    """"ollama/llama3" -> (True, "llama3"); anything else -> (False, model unchanged).

    Ollama keys and cost-bearing provider keys are kept in separate pools —
    without the prefix, a typo'd model name could silently round-robin onto
    whichever pool happens to have a matching id, which is exactly the kind
    of surprise a proxy like this should never produce.
    """
    if model.startswith(OLLAMA_PREFIX):
        return True, model[len(OLLAMA_PREFIX):]
    return False, model


def _filter_by_pool(keys: list[BackendKey], want_ollama: bool) -> list[BackendKey]:
    return [k for k in keys if (k.provider == "ollama") == want_ollama]


async def resolve_virtual_key(request: Request, authorization: str | None = Header(default=None)) -> VirtualKey:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    token = authorization.removeprefix("Bearer ").removeprefix("bearer ")

    store: VirtualKeyStore = request.app.state.virtual_key_store
    vkey = store.get_by_token(token)
    if vkey is None or not vkey.enabled:
        raise HTTPException(status_code=401, detail="invalid or revoked API key")

    limiter: RateLimiter = request.app.state.rate_limiter
    allowed, retry_after = limiter.check(vkey.id, vkey.rate_limit_per_min)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"rate limit exceeded for API key '{vkey.label}'",
            headers={"Retry-After": str(retry_after)},
        )

    return vkey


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


def _no_keys_error(*, is_ollama: bool = False) -> UpstreamError:
    message = (
        "no local Ollama backend enabled — check TOKENBALANCER_OLLAMA_ENABLED/OLLAMA_BASE_URL"
        if is_ollama
        else "no backend keys configured — add one via the admin API or TOKENBALANCER_BACKEND_API_KEY"
    )
    return UpstreamError(
        message,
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


def _record_chat_audit(
    usage_writer: UsageWriter,
    *,
    request_id: str,
    virtual_key_id: str,
    client_model: str,
    outcome: str,
    status_code: int,
    backend_key_id: str | None = None,
) -> None:
    """One audit row per client-facing outcome — not per backend-key retry
    attempt — so this is the record that answers "what did this virtual key
    get back," which is the OSINT/legal-relevant question, not "how many
    backends did the proxy try internally." """
    usage_writer.record(
        AuditEvent(
            action="chat.completion",
            actor_type="virtual_key",
            actor_id=virtual_key_id,
            resource_type="model",
            resource_id=client_model,
            outcome=outcome,
            status_code=status_code,
            request_id=request_id,
            details={"backend_key_id": backend_key_id} if backend_key_id else None,
        )
    )


@router.get("/models")
async def list_models(request: Request, _vkey: VirtualKey = Depends(resolve_virtual_key)) -> JSONResponse:
    key_store: KeyStore = request.app.state.key_store
    client: httpx.AsyncClient = request.app.state.http_client
    request_id = request.state.request_id

    keys = await key_store.list_keys(enabled_only=True)
    seen_ids: set[str] = set()
    models: list[dict] = []
    for key in keys:
        try:
            for model in await _adapter_for(key, client).list_models():
                model_id = model.get("id")
                if key.provider == "ollama" and model_id is not None:
                    model = {**model, "id": f"{OLLAMA_PREFIX}{model_id}"}
                    model_id = model["id"]
                if model_id not in seen_ids:
                    seen_ids.add(model_id)
                    models.append(model)
        except UpstreamError as exc:
            logger.warning(
                "upstream_error", reason="list_models_failed", backend_key_id=key.id, status_code=exc.status_code
            )

    return JSONResponse(content={"object": "list", "data": models}, headers={"X-Request-ID": request_id})


@router.post("/chat/completions")
async def chat_completions(
    request: Request, body: ChatCompletionRequest, vkey: VirtualKey = Depends(resolve_virtual_key)
):
    key_store: KeyStore = request.app.state.key_store
    client: httpx.AsyncClient = request.app.state.http_client
    selector: KeySelector = request.app.state.key_selector
    usage_writer: UsageWriter = request.app.state.usage_writer
    request_id = request.state.request_id

    is_ollama, upstream_model = _split_model(body.model)
    payload = body.model_dump(exclude_none=True)
    payload["model"] = upstream_model

    all_keys = await key_store.list_keys(enabled_only=True)
    candidates = _filter_by_pool(all_keys, want_ollama=is_ollama)
    if not candidates:
        no_keys = _no_keys_error(is_ollama=is_ollama)
        _record_chat_audit(
            usage_writer, request_id=request_id, virtual_key_id=vkey.id, client_model=body.model,
            outcome="error", status_code=no_keys.status_code,
        )
        return _error_response(no_keys, request_id)

    max_attempts = min(len(candidates), MAX_ATTEMPTS_CAP)

    if body.stream:
        return await _chat_completions_stream(
            candidates, payload, max_attempts, client, selector, usage_writer, vkey.id, request_id, body.model
        )
    return await _chat_completions_sync(
        candidates, payload, max_attempts, client, selector, usage_writer, vkey.id, request_id, body.model
    )


async def _chat_completions_sync(
    candidates: list[BackendKey],
    payload: dict,
    max_attempts: int,
    client: httpx.AsyncClient,
    selector: KeySelector,
    usage_writer: UsageWriter,
    virtual_key_id: str,
    request_id: str,
    client_model: str,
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
            usage_writer.record(BackendUsageEvent(backend_key_id=key.id, success=False))
            logger.warning(
                "upstream_error", reason="chat_completion_failed", backend_key_id=key.id, status_code=exc.status_code
            )
            last_error = exc
            if exc.status_code in RETRYABLE_STATUS_CODES:
                selector.cooldown(key.id, exc.retry_after or DEFAULT_COOLDOWN_SECONDS)
                continue
            usage_writer.record(VirtualKeyUsageEvent(virtual_key_id=virtual_key_id))
            _record_chat_audit(
                usage_writer, request_id=request_id, virtual_key_id=virtual_key_id, client_model=client_model,
                outcome="error", status_code=exc.status_code, backend_key_id=key.id,
            )
            return _error_response(exc, request_id)

        selector.finish_request(key.id)
        usage = result.get("usage") or {}
        usage_writer.record(
            BackendUsageEvent(
                backend_key_id=key.id,
                success=True,
                tokens_in=usage.get("prompt_tokens"),
                tokens_out=usage.get("completion_tokens"),
            )
        )
        usage_writer.record(VirtualKeyUsageEvent(virtual_key_id=virtual_key_id, tokens=usage.get("total_tokens")))
        _record_chat_audit(
            usage_writer, request_id=request_id, virtual_key_id=virtual_key_id, client_model=client_model,
            outcome="success", status_code=200, backend_key_id=key.id,
        )
        return JSONResponse(content=result, headers={"X-Request-ID": request_id})

    usage_writer.record(VirtualKeyUsageEvent(virtual_key_id=virtual_key_id))
    final_error = last_error or _all_exhausted_error(selector.soonest_available_in(candidates))
    _record_chat_audit(
        usage_writer, request_id=request_id, virtual_key_id=virtual_key_id, client_model=client_model,
        outcome="error", status_code=final_error.status_code,
    )
    return _error_response(final_error, request_id)


async def _chat_completions_stream(
    candidates: list[BackendKey],
    payload: dict,
    max_attempts: int,
    client: httpx.AsyncClient,
    selector: KeySelector,
    usage_writer: UsageWriter,
    virtual_key_id: str,
    request_id: str,
    client_model: str,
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
            usage_writer.record(BackendUsageEvent(backend_key_id=key.id, success=False))
            logger.warning(
                "upstream_error", reason="stream_start_failed", backend_key_id=key.id, status_code=exc.status_code
            )
            last_error = exc
            if exc.status_code in RETRYABLE_STATUS_CODES:
                selector.cooldown(key.id, exc.retry_after or DEFAULT_COOLDOWN_SECONDS)
                continue
            usage_writer.record(VirtualKeyUsageEvent(virtual_key_id=virtual_key_id))
            _record_chat_audit(
                usage_writer, request_id=request_id, virtual_key_id=virtual_key_id, client_model=client_model,
                outcome="error", status_code=exc.status_code, backend_key_id=key.id,
            )
            return _error_response(exc, request_id)

        # Streaming has started against this key: no more retries from here.
        # A failure now terminates the client's stream rather than being retried,
        # so we never risk double-billing or duplicate partial output.
        usage_writer.record(BackendUsageEvent(backend_key_id=key.id, success=True))
        usage_writer.record(VirtualKeyUsageEvent(virtual_key_id=virtual_key_id))
        _record_chat_audit(
            usage_writer, request_id=request_id, virtual_key_id=virtual_key_id, client_model=client_model,
            outcome="success", status_code=200, backend_key_id=key.id,
        )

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

    usage_writer.record(VirtualKeyUsageEvent(virtual_key_id=virtual_key_id))
    final_error = last_error or _all_exhausted_error(selector.soonest_available_in(candidates))
    _record_chat_audit(
        usage_writer, request_id=request_id, virtual_key_id=virtual_key_id, client_model=client_model,
        outcome="error", status_code=final_error.status_code,
    )
    return _error_response(final_error, request_id)
