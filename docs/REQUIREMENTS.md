# Requirements

Scope: v1 of TokenBalancer Proxy, a local-first, self-hosted, Dockerized API proxy.
MUST items are required for v1. SHOULD items are strongly desired but can slip a phase.
NICE items are explicitly out of scope for v1 — tracked so we don't accidentally build them early.

## MUST (v1)

- **OpenAI-compatible API**: `/v1/chat/completions` (streaming + non-streaming) and `/v1/models`, usable as a drop-in `base_url` for any OpenAI SDK client (Cursor, agents, scripts).
- **Multiple backend keys/accounts**: configured via `.env` / YAML, one or more per provider (OpenAI, xAI/Grok, Groq, local Ollama). Selection strategy picks a key per request; automatic retry against a different key on `429`, `5xx`, or timeout.
- **Usage tracking per backend key**: request count, tokens (when the provider returns them), last_used timestamp, error count — persisted in a single local SQLite file.
- **Virtual client keys**: issued by the proxy, hashed at rest, used by callers instead of raw provider keys. Each has per-client rate limits and free-form metadata (owner, project tag).
- **Local Ollama as first-class**: model-name routing (`ollama/<model>` prefix or a configured local-model list) at zero marginal cost, no API key required.
- **Admin endpoints**: create/list/revoke backend keys and virtual keys, plus `/admin/backend-keys/usage` as the live usage dashboard (JSON now, UI later). Protected by a separate master key, compared in constant time.
- **Structured logging**: JSON logs via structlog, one request ID per inbound request, propagated through retries and into error responses.
- **Clean error responses**: OpenAI-shaped error JSON, `retry_after` populated when derivable from a provider's rate-limit response.
- **Docker one-command deploy**: `docker compose up --build` produces a healthy `/health` on Linux/WSL2/Mac, non-root container user.

## SHOULD (v1, can slip to a fast-follow phase)

- ~~Pluggable selection strategies (round-robin, least-loaded, weighted) behind one interface.~~ Done — see `selection.SelectionStrategy` and `TOKENBALANCER_SELECTION_STRATEGY`.
- ~~Config hot-reload for backend/virtual keys without a container restart.~~ Done — see ARCHITECTURE.md's "What's hot-reloadable vs. what needs a restart" table for the full audit, including the two gaps it found and closed: virtual keys previously had no in-place edit (only delete+recreate, which broke the client's token), and the selection strategy had no live-update path at all.
- ~~Backend key encryption at rest (Fernet, key supplied via env, documented as the one secret that matters).~~ Done — see `encryption.py`.

## NICE (explicitly deferred past v1)

- ~~Full audit logging (redacted) for legal/OSINT workflows.~~ Done — every mutating admin action (backend/virtual key CRUD, selection strategy changes) and every client-facing chat completion outcome lands in the `audit_log` table, redacted the same way structured logs are, readable via `GET /admin/audit-log`. Scope note: this is metadata (who/what/when/outcome), never prompt or response content — see ARCHITECTURE.md. Writes go through the same fire-and-forget queue as usage accounting: a write failure (disk full, DB locked) is logged and dropped rather than blocking the request, the same tradeoff already accepted for usage accounting below — a deliberate choice for a local-first tool, not a compliance-grade tamper-evident log.
- ~~Cost attribution / project tagging rollups for Veralogix-style reporting.~~ Done — `project_tag` on virtual keys, `GET /admin/usage-by-project`. Volume-based (requests/tokens), not a dollar figure; real cost attribution would need a per-model/provider pricing table, which is a separate, larger feature.
- Web usage dashboard (the SQLite data is there from day one; UI is a later, separate project).
- Prompt classification / PII redaction middleware hooks.
- Multi-process / multi-worker horizontal scaling (see ARCHITECTURE.md — v1 is intentionally single-process).

## Explicit non-goals

- Multi-tenant SaaS operation. This is a personal/small-team, local-first tool.
- Postgres/Redis/ClickHouse as required infrastructure. SQLite is the only datastore; if a future need genuinely outgrows SQLite, that is itself a decision point to re-evaluate the LiteLLM path (see VIBECODING_GUIDE.md), not a reason to bolt on more infra here.

## Edge cases that must be handled correctly, not just acknowledged

- **Streaming mid-failure**: if a backend connection drops partway through a stream, the client sees a clean terminated stream (not a hang), and usage accounting bills only the tokens actually delivered — never re-billed on retry, since a retry is a new request against a new backend key.
- **Missing usage data**: some providers omit `usage` on some responses (e.g. certain streaming configurations). Track what's available; do not estimate token counts by guessing — a null/absent token count is recorded as such, not silently coerced to zero.
- **All keys rate-limited simultaneously**: the client gets one clear `429` with a `retry_after` computed from the soonest-available backend key, not a generic timeout.
- **SQLite under contention**: WAL mode + a single async writer task consuming a queue. Reads never block on writes; writes never corrupt or lock out reads.
- **Disk full / DB unwritable**: usage writes fail closed (log + drop the write), request-serving continues — a full disk must never take down proxying.
