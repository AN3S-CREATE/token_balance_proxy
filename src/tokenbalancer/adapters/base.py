from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any


class ProviderAdapter(ABC):
    """Common interface every backend provider (OpenAI, xAI, Groq, Ollama, ...) implements.

    A single OpenAICompatibleAdapter instance, parameterized by base_url and
    auth header, covers every provider whose wire format matches OpenAI's
    /chat/completions — which is most of them. Providers with a genuinely
    different shape (Ollama's native API, Anthropic-native, Bedrock) get
    their own adapter.
    """

    @abstractmethod
    async def list_models(self) -> list[dict[str, Any]]:
        """Return models in OpenAI's `GET /v1/models` `data` shape."""

    @abstractmethod
    async def chat_completion(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Non-streaming chat completion. Returns the raw OpenAI-shaped response JSON."""

    @abstractmethod
    def chat_completion_stream(self, payload: dict[str, Any]) -> AsyncIterator[bytes]:
        """Streaming chat completion. Yields raw SSE chunk bytes as they arrive from upstream,
        forwarded without buffering the full response."""
