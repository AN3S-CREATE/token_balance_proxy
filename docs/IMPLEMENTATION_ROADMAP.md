# Implementation Roadmap

Follow these phases strictly. Each phase ends with a working, demoable vertical slice — something you can `curl` or point Cursor at — before moving on. Don't start a phase's code until the previous phase's demo works end-to-end.

## Phase 0 — Bootstrap (this session)

- Reference docs (this set) written and internally consistent.
- `docker compose up --build` produces a healthy `GET /health`.
- Minimal `src/` structure, config loading, structured logging with request IDs.
- **Demo**: `curl localhost:8000/health` → `{"status": "ok"}`, with a structured log line showing the request ID.

## Phase 1 — Single-key passthrough proxy

- One backend key (from `.env`), one provider adapter (`OpenAICompatibleAdapter`), no selection logic yet.
- `/v1/chat/completions` — streaming and non-streaming — and `/v1/models`, fully working against a real provider.
- Clean OpenAI-shaped error responses on upstream failure (no retry/failover yet — that's Phase 2).
- **Demo**: point Cursor (or `curl`) at `http://localhost:8000/v1` with a dummy/static bearer token, get a real streamed completion, watch structured logs show the request flowing through with timing.

## Phase 2 — Multiple keys, selection, failover

- Config supports N backend keys per provider.
- Key selector: start with round-robin, add least-loaded (in-flight request count) scoring.
- Automatic retry against a different key on `429`/`5xx`/timeout, bounded retry count, before any bytes have streamed to the client.
- Usage tracking persisted to SQLite (WAL mode, single async writer queue) — requests/tokens/errors/last_used per backend key.
- Admin `GET /admin/backend-keys/usage` goes live.
- **Demo**: configure 2+ OpenAI (or mixed OpenAI/Groq) keys, force one into a simulated rate limit, watch the proxy fail over transparently and the usage dashboard reflect both keys.

## Phase 3 — Virtual client keys, auth, per-client rate limiting

- Admin endpoints to issue/list/revoke virtual keys (hashed at rest, shown once on creation).
- Auth dependency: virtual key → constant-time hash lookup, 401 on miss/revoked.
- Per-client rate limiting (token bucket, in-memory), 429 with `retry_after` on breach.
- Master key for admin routes, separate from virtual keys.
- **Demo**: create two virtual keys with different rate limits, show both working concurrently from two "clients" (two terminal windows / two Cursor windows), one hitting its rate limit while the other keeps working.

## Phase 4 — Local Ollama integration + polish

- Local Ollama as a backend key with `provider: "ollama"`, auto-seeded on first run (zero-cost, no key required). Reuses `OpenAICompatibleAdapter` rather than a separate adapter class, since Ollama's own `/v1` endpoint already speaks the same wire format — see ARCHITECTURE.md. Model routing via the `ollama/<model>` prefix, stripped before forwarding; Ollama keys and cost-bearing keys are never in the same candidate pool. Still participates in `/v1/models` (ids prefixed with `ollama/`).
- Graceful degradation: DB locked/disk full doesn't take down request serving (writes fail closed, logged).
- Docs polish: top-level README quickstart gets a real "clone, copy `.env.example`, `docker compose up`, create a virtual key, point Cursor at it" walkthrough that a future-you can follow cold.
- **Demo**: a single proxy instance serving OpenAI, Groq, and local Ollama models side by side through one `base_url`, with the usage dashboard showing cost-bearing vs. zero-cost traffic split.

## After v1

Backlog, not committed: pluggable selection strategies as a formal interface, config hot-reload, backend key encryption at rest, audit logging hooks, a real usage dashboard UI, cost/project tagging. See REQUIREMENTS.md's NICE section — pull items from there deliberately, one at a time, each with its own demo.

## When to reconsider the LiteLLM path

This roadmap assumes the lean, SQLite-only, single-process design is the right call (see VIBECODING_GUIDE.md for the reasoning). Re-open that decision if, during any phase, you find yourself:

- reimplementing multi-provider request/response translation for providers that *aren't* OpenAI-compatible (Anthropic-native, Bedrock, Vertex) — that's exactly LiteLLM's core value and is expensive to redo well;
- needing real multi-process/horizontal scaling — at that point the single-writer-SQLite and in-process-state assumptions break anyway;
- spending more than a session fighting a provider-specific streaming quirk that a mature library has already solved.

If any of those happen, stop, write down what's fighting you, and propose the pivot explicitly rather than pushing through.
