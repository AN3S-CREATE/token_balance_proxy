# Architecture

## Shape of the system

```
Client (Cursor / agent / curl)
        │  Authorization: Bearer <virtual key>
        ▼
   FastAPI app (single Uvicorn worker)
        │
        ├─ auth: virtual key lookup (hash compare, constant-time) + rate limit check
        ├─ router: model name → provider adapter
        ├─ key selector: pick a healthy backend key for that provider
        ├─ provider adapter: httpx async call (stream or non-stream)
        │       │
        │       ├─ success → stream/return response, record usage
        │       └─ 429/5xx/timeout → mark key cooling down, retry with next key
        │
        └─ usage writer (async queue) → SQLite (WAL mode)
```

## Why single-process, single-worker

The key selector (least-loaded / round-robin scoring) and the in-memory rate limiter both live in process memory for hot-path performance — no Redis, no cross-process coordination. Running Uvicorn with `--workers > 1` would give each worker an independent, inconsistent view of "which backend key is least loaded," defeating the load balancer. **This is a deliberate v1 constraint, not an oversight.** A single async process handles high concurrency for this workload just fine (I/O-bound HTTP proxying); if wall-clock CPU ever becomes the bottleneck, that's the trigger to revisit — likely by moving shared state to SQLite/Redis rather than by naively adding workers.

## Adapter pattern

```
ProviderAdapter (ABC)
 ├─ list_models() -> list[ModelInfo]
 ├─ chat_completion(request) -> ChatCompletionResponse       # non-streaming
 └─ chat_completion_stream(request) -> AsyncIterator[bytes]  # SSE chunks, passthrough

OpenAICompatibleAdapter(ProviderAdapter)   # OpenAI, xAI/Grok, Groq, AND Ollama — see below
```

Every provider adapter takes a `base_url` and a backend key from config; `OpenAICompatibleAdapter` covers OpenAI, xAI, and Groq because they all implement the same `/chat/completions` request/response shape — the adapter is parameterized by base URL and auth header, not re-implemented per provider.

**Ollama turned out not to need its own adapter class.** The original plan (see IMPLEMENTATION_ROADMAP.md's Phase 4) was a separate `OllamaAdapter` for "no key, different base URL convention." But Ollama ships its own OpenAI-compatible `/v1/chat/completions` and `/v1/models` endpoints, so from this codebase's perspective it's just another `OpenAICompatibleAdapter` instance — `base_url` pointing at the local Ollama install, `api_key` an unused placeholder string (Ollama's OpenAI-compat layer ignores auth). What Ollama does need, and what actually justified a Phase 4 change, is **request routing**: a backend key with `provider: "ollama"` is kept in a separate candidate pool from every cost-bearing provider, selected only when the client requests a model with the `ollama/<model>` prefix (stripped before forwarding). Without that separation, a typo'd model name could silently round-robin onto whichever pool happened to have a matching id — see `_split_model`/`_filter_by_pool` in `routers/openai_compat.py`.

## Key selection strategy

`KeySelector` owns cooldown filtering and in-flight bookkeeping; the actual "which of these available keys" decision is delegated to a pluggable `SelectionStrategy` (`selection.py`), chosen at startup via `TOKENBALANCER_SELECTION_STRATEGY`:

- `least_loaded` (default) — fewest in-flight requests first, ties broken by least-recently-picked.
- `round_robin` — strict rotation by recency, ignoring load entirely.
- `weighted` — random choice weighted by each backend key's `weight` (set via the admin API), for accounts with materially different quotas.

A strategy only ever sees candidates already filtered to "available" (not in cooldown) — it never has to reason about failures or timing itself. An unrecognized strategy name logs a warning and falls back to `least_loaded` rather than failing startup over a config typo.

## Data model (SQLite, one file: `data/tokenbalancer.db`)

- `backend_keys` — id, provider, label, api_key (Fernet-encrypted at rest, see encryption.py), base_url, enabled, created_at
- `backend_key_usage` — backend_key_id, requests, tokens_in, tokens_out, errors, last_used_at (rolled up)
- `virtual_keys` — id, key_hash, label, owner, project_tag, rate_limit_per_min, enabled, created_at
- `virtual_key_usage` — virtual_key_id, requests, tokens, last_used_at
- `audit_log` — id, created_at, request_id, actor_type (`admin` | `virtual_key`), actor_id, action, resource_type, resource_id, outcome, status_code, details (JSON, redacted) — the raw per-request record `backend_key_usage`'s rollup doesn't keep; see "Audit trail" below.

WAL mode is enabled at connection time. Usage accounting and audit-log writes both go through the same one `asyncio.Queue` consumed by a single background task (`UsageWriter`, despite the name — see usage_writer.py) — this sidesteps SQLite's single-writer limitation without needing an external lock manager. Admin CRUD (creating/editing/deleting keys) writes directly instead, since those are low-frequency and not on the hot request path.

## Audit trail

`GET /admin/audit-log` (newest first, filterable by `action`/`actor_id`) answers "who did what, when" for legal/OSINT workflows — the original motivating use case (see VIBECODING_GUIDE.md). Two kinds of events land there:

- Every mutating admin action — `backend_key.create`/`.delete`, `virtual_key.create`/`.update`/`.delete`, `selection_strategy.update` — recorded with `actor_type="admin"` (the shared master key has no per-admin identity to attribute finer than that) and `resource_id` set to whatever was changed.
- Every client-facing chat completion outcome — `actor_type="virtual_key"`, `actor_id` the virtual key's id, `resource_id` the model the client asked for, `outcome`/`status_code` the result the client actually saw. One row per client-facing outcome, not one per internal backend-key retry — a request that failed against one backend key and succeeded on retry against another produces a single `success` row, because "what did this virtual key get back" is the audit-relevant question, not "how many backends did the proxy try internally."

`details` is redacted with the same field-name rules the structured logs use (`logging.redact`) before it's persisted — but the real safeguard is upstream of that: nothing writes a virtual key's plaintext token or a backend `api_key` into an `AuditEvent.details` dict in the first place. **Scope note**: this is metadata only — action, actor, resource, outcome, timestamps. It never includes prompt or response content; that's a materially different (and larger) feature (see REQUIREMENTS.md's "Prompt classification / PII redaction" NICE item, still deferred). It's also not a tamper-evident or guaranteed-durable log: like usage accounting, a write failure (disk full, DB locked) is logged and the event dropped rather than blocking the request that triggered it — a deliberate tradeoff for a local-first tool, not a compliance-grade audit system.

## Request lifecycle (chat completions)

1. Middleware assigns a request ID (or reuses an inbound `X-Request-ID`), binds it to structlog context.
2. Auth dependency resolves the virtual key (hash lookup), checks its rate limit (token bucket, in-memory).
3. Model name resolved to a provider + candidate backend keys (e.g. `gpt-4o` → OpenAI keys; `ollama/llama3` → the local Ollama adapter, no key needed).
4. Key selector picks the best candidate (Phase 1: single hardcoded key; Phase 2: round-robin/least-loaded across many).
5. Adapter issues the httpx call. Non-streaming: await, return JSON. Streaming: open an httpx stream, wrap it in a `StreamingResponse` generator that forwards chunks as they arrive.
6. On `429`/`5xx`/timeout before any bytes are streamed to the client: mark the key cooling down, retry against the next candidate key, up to a small bounded retry count. Once streaming has started, a mid-stream failure is surfaced to the client as a terminated stream — it is not silently retried, to avoid duplicate partial output.
7. Usage (tokens if present, request count, error/success) is pushed onto the writer queue — never awaited synchronously on the request path.

## What's hot-reloadable vs. what needs a restart

An audit of every config-driven piece of state, since it's easy to assume something is live when it isn't:

| Setting | Live via admin API? | Notes |
|---|---|---|
| Backend keys (key, base_url, weight, enabled) | Yes | `POST/DELETE /admin/backend-keys` writes straight to SQLite; `list_keys()` has no cache, so changes are visible on the very next request. |
| Virtual keys (rate limit, label, owner, project_tag, enabled) | Yes | `PATCH /admin/virtual-keys/{id}` edits in place — the token itself never changes. Before this endpoint existed, the only way to change a client's rate limit was delete-and-recreate, which issues a new token and breaks that client. `enabled: false` is a soft revoke (reversible), unlike `DELETE` (permanent). |
| Selection strategy | Yes, but ephemeral | `PUT /admin/selection-strategy` takes effect on the next key pick. There's no persistence layer for this one string, so a restart reverts to whatever `TOKENBALANCER_SELECTION_STRATEGY` is set to — adding a settings table just for this would be disproportionate to the problem. |
| Local Ollama (enabled, base_url) | Only pre-seed | `TOKENBALANCER_OLLAMA_*` env vars are consulted once, on first startup against an empty `backend_keys` table. Once seeded, the `ollama-local` row is an ordinary backend key — edit it via the admin API like any other, no restart needed. Editing the env var itself does nothing after that first run (by design, same as `TOKENBALANCER_BACKEND_KEYS_JSON`). |
| Admin master key, request timeout, log level, host/port | No | Process-level bootstrap config, read once at startup (`pydantic-settings` + `@lru_cache`). Changing these always requires a restart — this is standard 12-factor behavior, not a gap, and isn't worth building a config-watcher for. |

## Security posture

- Virtual keys: generated by the proxy, shown once, stored only as a hash; comparisons are constant-time.
- Backend keys: never logged (redacted in structlog processors by field name — but see encryption.py's note on identifier fields like `backend_key_id` that merely contain "key" and must stay visible); always encrypted at rest with a Fernet key from `TOKENBALANCER_ENCRYPTION_KEY`, or an auto-generated one persisted to `data/encryption.key` (0600) if that's unset. That key file is the one secret that actually matters here — anyone with both it and the SQLite file recovers every backend API key.
- Admin endpoints require a separate master key (`X-Admin-Key`), distinct from any virtual key, constant-time compared.
- Container runs as a non-root user; only the app port is exposed.
