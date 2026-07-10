import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from tokenbalancer.adapters.base import ProviderAdapter
from tokenbalancer.adapters.errors import UpstreamError


class OpenAICompatibleAdapter(ProviderAdapter):
    """Adapter for any provider that speaks OpenAI's wire format: OpenAI, xAI/Grok, Groq, etc.

    Parameterized by base_url + api_key rather than subclassed per provider —
    the request/response shape is identical, only the endpoint and key differ.
    """

    def __init__(self, *, base_url: str, api_key: str, client: httpx.AsyncClient) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._client = client

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}"}

    async def list_models(self) -> list[dict[str, Any]]:
        try:
            response = await self._client.get(f"{self._base_url}/models", headers=self._headers())
        except httpx.HTTPError as exc:
            raise UpstreamError(f"upstream request failed: {exc}", status_code=502) from exc
        self._raise_for_upstream_error(response)
        return response.json().get("data", [])

    async def chat_completion(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            response = await self._client.post(
                f"{self._base_url}/chat/completions",
                json={**payload, "stream": False},
                headers=self._headers(),
            )
        except httpx.HTTPError as exc:
            raise UpstreamError(f"upstream request failed: {exc}", status_code=502) from exc
        self._raise_for_upstream_error(response)
        return response.json()

    async def chat_completion_stream(self, payload: dict[str, Any]) -> AsyncIterator[bytes]:
        try:
            async with self._client.stream(
                "POST",
                f"{self._base_url}/chat/completions",
                json={**payload, "stream": True},
                headers=self._headers(),
            ) as response:
                if response.status_code >= 400:
                    body = await response.aread()
                    self._raise_for_upstream_error(response, body=body)
                async for chunk in response.aiter_raw():
                    yield chunk
        except httpx.HTTPError as exc:
            raise UpstreamError(f"upstream request failed: {exc}", status_code=502) from exc

    def _raise_for_upstream_error(self, response: httpx.Response, *, body: bytes | None = None) -> None:
        if response.status_code < 400:
            return

        retry_after = None
        if "retry-after" in response.headers:
            try:
                retry_after = int(float(response.headers["retry-after"]))
            except ValueError:
                retry_after = None

        message = f"upstream returned HTTP {response.status_code}"
        error_type = "rate_limit_error" if response.status_code == 429 else "upstream_error"
        code = str(response.status_code)

        try:
            raw = body if body is not None else response.content
            error_obj = json.loads(raw).get("error", {})
            message = error_obj.get("message", message)
            error_type = error_obj.get("type", error_type)
            code = error_obj.get("code", code)
        except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
            pass

        raise UpstreamError(
            message,
            status_code=response.status_code,
            error_type=error_type,
            code=code,
            retry_after=retry_after,
        )
