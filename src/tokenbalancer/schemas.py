from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="allow")

    role: str
    content: Any = None


class ChatCompletionRequest(BaseModel):
    """Typed for the fields we actually branch on; everything else (temperature,
    tools, response_format, etc.) passes through untouched via extra="allow" so
    the proxy never falls behind the OpenAI API surface."""

    model_config = ConfigDict(extra="allow")

    model: str
    messages: list[ChatMessage]
    stream: bool = False


class ErrorDetail(BaseModel):
    message: str
    type: str
    code: str | None = None
    retry_after: int | None = Field(default=None)


class ErrorResponse(BaseModel):
    error: ErrorDetail
