# API Spec

Base URL (local): `http://localhost:8000`

## Client-facing (OpenAI-compatible)

Authenticate with `Authorization: Bearer <virtual-key>`.

### `GET /health`
No auth. Returns 200 with `{"status": "ok"}` once the app is ready to serve.

### `GET /v1/models`
Returns the union of models reachable through configured backends, OpenAI `list models` shape:
```json
{"object": "list", "data": [{"id": "gpt-4o", "object": "model", "owned_by": "openai"}, {"id": "ollama/llama3", "object": "model", "owned_by": "ollama"}]}
```

### `POST /v1/chat/completions`
Standard OpenAI chat completion request body. `"stream": true` returns `text/event-stream` SSE chunks in the OpenAI streaming shape (`data: {...}\n\n`, terminated by `data: [DONE]\n\n`), forwarded from the selected backend as they arrive — no buffering the full response before forwarding.

Non-streaming returns the standard OpenAI completion JSON, including `usage` when the backend provider supplies it.

Every response (streaming and non-streaming) includes an `X-Request-ID` header.

### Error shape
OpenAI-compatible error envelope on all 4xx/5xx:
```json
{"error": {"message": "...", "type": "rate_limit_error", "code": "all_keys_exhausted", "retry_after": 12}}
```
`retry_after` (seconds, integer) is populated whenever derivable from an upstream response; omitted otherwise. `X-Request-ID` is present on error responses too, so a user can hand it back for debugging.

## Admin

Authenticate with `X-Admin-Key: <master-key>`, compared in constant time. Never accessible via a virtual key.

Live since Phase 2:
- `POST /admin/backend-keys` — register a backend key (`provider`, `label`, `api_key`, `base_url`; `id` optional, auto-generated if omitted). Upserts by `id`.
- `GET /admin/backend-keys` — list backend keys (`api_key` never returned, only id/label/provider/base_url/enabled/created_at).
- `DELETE /admin/backend-keys/{id}` — revoke.
- `GET /admin/backend-keys/usage` — the usage dashboard: per-key requests/tokens/errors/last_used.

Land in Phase 3:
- `POST /admin/virtual-keys` — issue a virtual key (returned once, in plaintext, at creation only).
- `GET /admin/virtual-keys` — list virtual keys (hash/metadata only).
- `DELETE /admin/virtual-keys/{id}` — revoke.
