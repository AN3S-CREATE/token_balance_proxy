# API Spec

Base URL (local): `http://localhost:8000`

## Client-facing (OpenAI-compatible)

Authenticate with `Authorization: Bearer <virtual-key>` (issued via `POST /admin/virtual-keys` below). A missing/invalid/revoked key returns `401` (`type: "authentication_error"`); exceeding that key's own per-minute rate limit returns `429` (`type: "rate_limit_error"`, `retry_after` populated) before the request ever reaches a backend key.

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
- `POST /admin/backend-keys` — register a backend key (`provider`, `label`, `api_key`, `base_url`; `id` optional, auto-generated if omitted; `weight` optional, default 1, only used by the `weighted` selection strategy). Upserts by `id`.
- `GET /admin/backend-keys` — list backend keys (`api_key` never returned, only id/label/provider/base_url/enabled/weight/created_at).
- `DELETE /admin/backend-keys/{id}` — revoke.
- `GET /admin/backend-keys/usage` — the usage dashboard: per-key requests/tokens/errors/last_used.

Live since Phase 3:
- `POST /admin/virtual-keys` — issue a virtual key (`label`, optional `owner`, optional `project_tag`, optional `rate_limit_per_min` default 60). The plaintext `key` is returned once, in this response, and never again — only its SHA-256 hash is stored.
- `GET /admin/virtual-keys` — list virtual keys with usage: id/label/owner/project_tag/rate_limit_per_min/enabled/created_at plus requests/tokens/last_used_at. Never includes the key itself.
- `DELETE /admin/virtual-keys/{id}` — revoke immediately (removed from both SQLite and the in-memory auth cache).

Live since the config hot-reload audit:
- `PATCH /admin/virtual-keys/{id}` — edit `label`/`owner`/`project_tag`/`rate_limit_per_min`/`enabled` in place; the token never changes. Only fields present in the request body are changed. Takes effect on the client's very next request. `enabled: false` is a reversible soft revoke, unlike `DELETE`.
- `GET /admin/selection-strategy` — the currently active key selection strategy (`least_loaded` | `round_robin` | `weighted`).
- `PUT /admin/selection-strategy` — change it (`{"strategy": "..."}`), effective on the very next key pick. `400` on an unrecognized name. Ephemeral: a restart reverts to `TOKENBALANCER_SELECTION_STRATEGY` (see ARCHITECTURE.md).

Live since cost/project tagging:
- `GET /admin/usage-by-project` — every virtual key's usage summed by `project_tag`: `project_tag`, `virtual_keys` (count sharing that tag), `requests`, `tokens`, `last_used_at`. Untagged keys are grouped under `"(untagged)"` rather than dropped. This is request/token volume, not a dollar cost — there's no per-model/provider pricing table behind it.

Live since audit logging:
- `GET /admin/audit-log` — the audit trail, newest first: every mutating admin action plus every client-facing chat completion outcome. Query params: `limit` (default 100, capped at 500), `offset`, `action` (exact match, e.g. `chat.completion`, `virtual_key.update`), `actor_id` (exact match — a virtual key's id; admin actions have no `actor_id`, use `resource_id` instead to find changes made *to* a given key). Each entry: `id`, `created_at`, `request_id`, `actor_type` (`admin` | `virtual_key`), `actor_id`, `action`, `resource_type`, `resource_id`, `outcome` (`success` | `error`), `status_code`, `details` (redacted JSON object, or `null`). Metadata only — never prompt/response content. See ARCHITECTURE.md's "Audit trail" section.
