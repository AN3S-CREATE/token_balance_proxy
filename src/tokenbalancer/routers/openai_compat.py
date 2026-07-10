from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from tokenbalancer.adapters.errors import UpstreamError
from tokenbalancer.logging import get_logger
from tokenbalancer.schemas import ChatCompletionRequest, ErrorDetail, ErrorResponse

router = APIRouter(prefix="/v1", tags=["openai-compatible"])
logger = get_logger(__name__)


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


@router.get("/models")
async def list_models(request: Request, _token: str = Depends(require_bearer_token)) -> dict:
    adapter = request.app.state.adapter
    request_id = request.state.request_id
    try:
        models = await adapter.list_models()
    except UpstreamError as exc:
        logger.warning("upstream_error", reason="list_models_failed", status_code=exc.status_code)
        return _error_response(exc, request_id)
    return {"object": "list", "data": models}


@router.post("/chat/completions")
async def chat_completions(
    request: Request, body: ChatCompletionRequest, _token: str = Depends(require_bearer_token)
):
    adapter = request.app.state.adapter
    request_id = request.state.request_id
    payload = body.model_dump(exclude_none=True)

    if body.stream:
        try:
            first_chunk_iter = adapter.chat_completion_stream(payload)
            first_chunk = await first_chunk_iter.__anext__()
        except StopAsyncIteration:
            first_chunk = None
        except UpstreamError as exc:
            logger.warning("upstream_error", reason="stream_start_failed", status_code=exc.status_code)
            return _error_response(exc, request_id)

        async def forward():
            if first_chunk is not None:
                yield first_chunk
            try:
                async for chunk in first_chunk_iter:
                    yield chunk
            except UpstreamError:
                logger.warning("upstream_error", reason="stream_interrupted", request_id=request_id)

        return StreamingResponse(
            forward(),
            media_type="text/event-stream",
            headers={"X-Request-ID": request_id},
        )

    try:
        result = await adapter.chat_completion(payload)
    except UpstreamError as exc:
        logger.warning("upstream_error", reason="chat_completion_failed", status_code=exc.status_code)
        return _error_response(exc, request_id)

    return JSONResponse(content=result, headers={"X-Request-ID": request_id})
