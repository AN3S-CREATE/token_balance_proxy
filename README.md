<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/veralogix-logo-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="assets/veralogix-logo-light.png">
  <img alt="Veralogix Group" src="assets/veralogix-logo-light.png" width="360">
</picture>

# TokenBalancer Proxy

**A local-first, self-hosted API proxy that pools and rotates LLM provider keys behind one OpenAI-compatible endpoint — with per-client rate limits, cost attribution, and a redacted audit trail.**

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB)](https://www.python.org/) [![FastAPI](https://img.shields.io/badge/framework-FastAPI-009688)](https://fastapi.tiangolo.com/) [![Tests](https://img.shields.io/badge/tests-76%20passing-8EE000)](#getting-started) [![License](https://img.shields.io/badge/license-unspecified-lightgrey)](#license)

---

## Overview

Every team running multiple people, agents, or IDE windows against OpenAI, xAI/Grok, Groq, or a local Ollama install eventually hits the same wall: rate limits, scattered API keys, and zero visibility into who spent what. TokenBalancer Proxy sits between your clients and those providers as a single `base_url` — it looks and behaves exactly like the OpenAI API, so any existing SDK, Cursor, or agent framework points at it with no code changes.

Behind that one endpoint, the proxy:

- **Pools multiple backend accounts per provider** and picks a key per request (least-loaded, round-robin, or weighted), automatically failing over to another key on `429`/`5xx`/timeout before the client ever sees an error.
- **Issues virtual client keys**, hashed at rest, each with its own per-minute rate limit — one noisy client never starves another.
- **Routes local Ollama traffic at zero marginal cost** via an `ollama/<model>` prefix, kept in a strictly separate pool from paid providers.
- **Tracks usage and cost attribution** per backend key and per `project_tag`, and writes a redacted audit trail of every admin action and chat completion outcome — built for teams that need to answer "who did what, when" (legal, OSINT, or just accountability).

**Who it's for:** small teams and internal platform groups running multiple LLM accounts across multiple people or automated agents, who want rate-limit resilience and spend visibility without adopting a multi-tenant SaaS gateway or standing up Postgres/Redis.

---

## Architecture

```mermaid
flowchart TD
    subgraph Clients["Clients"]
        A1["Cursor / IDE"]
        A2["Agent / Script"]
        A3["curl / SDK"]
    end

    subgraph Proxy["TokenBalancer Proxy — single Uvicorn worker"]
        MW["Request ID + structlog middleware"]
        AUTH["Virtual key auth\n(hash lookup, constant-time)"]
        RL["Rate limiter\n(in-memory token bucket)"]
        ROUTE["Model router\n(ollama/ prefix split)"]
        SEL["Key selector\n(least-loaded / round-robin / weighted)"]
        ADAPT["OpenAICompatibleAdapter\n(httpx async)"]
        AUD["AuditEvent + UsageEvent\n(async queue)"]
    end

    subgraph Writer["Single background writer task"]
        UW["UsageWriter"]
    end

    subgraph Store["SQLite — WAL mode"]
        DB1[("backend_keys\n(Fernet-encrypted)")]
        DB2[("virtual_keys")]
        DB3[("backend_key_usage /\nvirtual_key_usage")]
        DB4[("audit_log")]
    end

    subgraph Backends["Backend providers"]
        P1["OpenAI"]
        P2["xAI / Grok"]
        P3["Groq"]
        P4["Local Ollama"]
    end

    A1 & A2 & A3 -->|"Bearer tb-... "| MW --> AUTH --> RL --> ROUTE --> SEL --> ADAPT
    AUTH -.reads.-> DB2
    SEL -.reads.-> DB1
    ADAPT -->|429/5xx/timeout, retry| SEL
    ADAPT --> P1 & P2 & P3 & P4
    ADAPT --> AUD --> UW
    UW -->|"commit"| DB3
    UW -->|"commit"| DB4

    ADMIN["Admin API\n(X-Admin-Key)"] -.CRUD.-> DB1
    ADMIN -.CRUD.-> DB2
    ADMIN -.read.-> DB3
    ADMIN -.read.-> DB4
```

**Why single-process, single-worker.** The key selector's in-flight load counts and the rate limiter's token buckets both live in process memory for hot-path speed — no Redis, no cross-process coordination. Running multiple Uvicorn workers would give each one an inconsistent view of backend load, defeating the load balancer. This is a deliberate v1 constraint: an I/O-bound proxy workload doesn't need it, and the trigger to revisit is CPU becoming the bottleneck, not request volume.

**Why one SQLite file, not Postgres/Redis.** WAL mode plus a single `asyncio.Queue`-backed writer task sidesteps SQLite's single-writer limitation without external infrastructure. Reads never block on writes. It's one file you can `rsync` for backup, which matters more than horizontal scale for the team sizes this targets.

**Adapter pattern.** One `OpenAICompatibleAdapter`, parameterized by `base_url` and API key, covers OpenAI, xAI, Groq, *and* Ollama — Ollama ships its own OpenAI-compatible `/v1` endpoint, so no separate adapter class was needed. What Ollama *does* need is pool isolation: a backend key with `provider: "ollama"` is only ever selected for `ollama/<model>` requests, never silently mixed with paid-provider keys.

---

## Tech Stack

| Layer | Choice | Why |
|---|---|---|
| Language / runtime | Python 3.11+ | Async-first, matches the FastAPI/httpx ecosystem |
| Web framework | FastAPI + Uvicorn | Async request handling, OpenAPI schema for free, dependency injection for auth |
| HTTP client | httpx (async) | Streaming-capable client for proxying SSE completions |
| Datastore | SQLite (WAL) via `aiosqlite` | Single-file, zero-infrastructure persistence; sufficient for the target scale |
| Validation | Pydantic v2 + pydantic-settings | Request/response schemas and 12-factor env config |
| Logging | structlog | JSON logs, per-request IDs, field-name-based credential redaction |
| Encryption | `cryptography` (Fernet) | Backend API keys encrypted at rest |
| Packaging | Hatchling | Standard `pyproject.toml`-driven build |
| Testing | pytest + pytest-asyncio | 76 tests across unit, integration, and HTTP-layer suites |
| Deployment | Docker / docker-compose | Non-root container user, healthcheck, one-command `up --build` |

Explicitly **not** used: Postgres, Redis, Celery, or any multi-process/horizontal-scaling infrastructure — see [Technical Debt & Risks](#technical-debt--risks) for when that calculus should change.

---

## Key Features

- **OpenAI-compatible surface** — `/v1/chat/completions` (streaming + non-streaming) and `/v1/models`; point any OpenAI SDK client at it and it works unmodified.
- **Multi-key failover** — configure N keys per provider; a `429`/`5xx`/timeout triggers cooldown on that key and an automatic retry against the next, invisible to the client.
- **Pluggable selection strategies** — `least_loaded` (default), `round_robin`, or `weighted` (for accounts with unequal quotas), switchable live via the admin API with no restart.
- **Virtual client keys** — proxy-issued, hashed at rest, shown once on creation, each with an independent per-minute rate limit.
- **Local Ollama, zero marginal cost** — auto-seeded on first run, routed via an `ollama/` prefix, permanently isolated from paid-provider key pools.
- **Backend keys encrypted at rest** — Fernet, key supplied via env or auto-generated and persisted with `0600` permissions on first run.
- **Cost / project-tagging rollups** — tag virtual keys with a `project_tag`; `GET /admin/usage-by-project` sums requests/tokens across every contributor's key on that project.
- **Redacted audit trail** — every mutating admin action and every client-facing chat completion outcome lands in `audit_log`, field-redacted before it's persisted, queryable via `GET /admin/audit-log`.
- **Config hot-reload** — virtual key metadata, rate limits, and selection strategy are all editable live through the admin API; the ARCHITECTURE.md doc tracks exactly what is and isn't live vs. restart-required.
- **Clean OpenAI-shaped errors** — `retry_after` populated whenever derivable, consistent envelope across 401/429/5xx.

---

## API Walkthrough

There is no bundled web UI — the proxy is a pure API service. The `GET /admin/*` surface *is* the operator-facing product: every capability below is exercised through it.

### Client-facing (OpenAI-compatible)

```bash
# Point any OpenAI SDK at this base_url with a virtual key as the bearer token
curl -N -X POST localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer tb-..." \
  -H "Content-Type: application/json" \
  -d '{"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Say hi in 5 words"}], "stream": true}'
```

A missing/invalid key returns a `401` in the standard OpenAI error envelope; exceeding that key's rate limit returns `429` with `retry_after` populated — before the request ever reaches a backend provider.

### Admin: issue a virtual key

```bash
curl -X POST localhost:8000/admin/virtual-keys -H "X-Admin-Key: change-me" -H "Content-Type: application/json" \
  -d '{"label": "Cursor - laptop", "owner": "you", "project_tag": "veralogix-smart-mining", "rate_limit_per_min": 60}'
```
```json
{"id": "d13a09c0-...", "key": "tb-nReQ4H958m...", "label": "Cursor - laptop", "owner": "you",
 "project_tag": "veralogix-smart-mining", "rate_limit_per_min": 60, "enabled": true, "created_at": "2026-07-12 09:00:00.000"}
```
The `key` is shown once, here, and never again — only its SHA-256 hash is stored.

### Admin: live usage dashboard (JSON)

```bash
curl localhost:8000/admin/backend-keys/usage -H "X-Admin-Key: change-me"
```
```json
[{"id": "openai-1", "label": "OpenAI personal", "requests": 412, "tokens_in": 51200,
  "tokens_out": 36831, "errors": 3, "last_used_at": "2026-07-12 08:58:11.000"}]
```

### Admin: cost / project rollup

```bash
curl localhost:8000/admin/usage-by-project -H "X-Admin-Key: change-me"
```
```json
[{"project_tag": "veralogix-smart-mining", "virtual_keys": 3, "requests": 412,
  "tokens": 88031, "last_used_at": "2026-07-12 08:58:11.000"}]
```
Volume-based (requests/tokens), not a dollar figure — there's no per-model pricing table behind it.

### Admin: audit trail

```bash
curl "localhost:8000/admin/audit-log?action=chat.completion&limit=20" -H "X-Admin-Key: change-me"
```
```json
[{"id": "9c79ad2d-...", "created_at": "2026-07-12 08:58:11.123", "actor_type": "virtual_key",
  "actor_id": "d13a09c0-...", "action": "chat.completion", "resource_id": "gpt-4o-mini",
  "outcome": "success", "status_code": 200, "details": {"backend_key_id": "openai-1"}}]
```
Metadata only — action, actor, resource, outcome, timestamps. Never prompt or response content.

---

## Technical Debt & Risks

Documented honestly, most of these are conscious tradeoffs recorded in `docs/`, not oversights:

| Area | Risk | Status |
|---|---|---|
| **Horizontal scaling** | Key-selection state and rate limits live in process memory; running >1 worker gives each an inconsistent view of load. | By design for v1. Revisit only if CPU (not I/O) becomes the bottleneck — see `ARCHITECTURE.md`. |
| **Audit/usage write durability** | Both go through a fire-and-forget queue; a write failure (disk full, DB locked) is logged and dropped rather than blocking the request. | Deliberate — a full disk must never take down proxying. Not a compliance-grade tamper-evident log. |
| **Admin identity** | The admin API is gated by one shared master key with no per-admin identity — audit entries for admin actions record `actor_type: "admin"` but no individual actor. | Acceptable for the target team size; would need real admin accounts to scale further. |
| **No web dashboard** | Every metric (usage, cost rollups, audit trail) is JSON-only; there is no bundled UI. | Explicitly out of scope for this repo per `REQUIREMENTS.md` — the JSON surface is designed to be UI-ready. |
| **No prompt/PII redaction** | The audit trail and structured logs redact credentials by field name, but prompt/response *content* is never inspected or scrubbed. | Explicit non-goal — a separate, larger feature if ever needed. |
| **No license file** | The repository does not currently declare a license. | Should be resolved before any external distribution. |
| **Single SQLite file** | No built-in replication; the encryption key file and the DB file together are the entire secret/data surface. | Mitigated by WAL mode + single-writer discipline, but backup discipline is the operator's responsibility. |
| **CI coverage** | 76 passing tests cover unit/integration/HTTP layers, but there is no automated Docker build verification wired into CI at present. | Manual `docker compose up --build` verification is the current gate. |

---

## Impact on Organizations

- **Vendor and rate-limit resilience.** Pooling multiple accounts per provider turns "one team member hits a rate limit" from a work stoppage into a transparent failover — no code change on the client side.
- **Cost accountability without a FinOps platform.** `project_tag` rollups let a team see spend-by-initiative across every contributor's key, using infrastructure the team already runs, not a third-party billing dashboard.
- **Defensible audit trail for regulated or investigative work.** The redacted `audit_log` — who queried what model, when, with what outcome — is built for exactly the legal/OSINT accountability need called out in this project's own requirements, without shipping prompt content anywhere.
- **Data sovereignty.** Local-first by design: one SQLite file, self-hosted, no third-party proxy vendor sees your traffic or your provider keys.
- **Local model cost avoidance.** First-class Ollama routing means internal/experimental workloads can run at zero marginal cost, cleanly separated from metered traffic in every usage report.

---

## Getting Started

```bash
git clone <this-repo>
cd token_balance_proxy
cp .env.example .env
# edit .env: set TOKENBALANCER_BACKEND_KEYS_JSON for multiple accounts,
# or TOKENBALANCER_BACKEND_API_KEY/BASE_URL for a single one to start

docker compose up --build
```

```bash
curl localhost:8000/health
# {"status": "ok"}
```

### Local development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

`docker compose up` mounts `./src` into the container and runs Uvicorn with `--reload`, so local edits take effect without a rebuild.

### Docs

Read these in order before making changes — they are the project's actual source of design intent:

- `docs/REQUIREMENTS.md` — what must work, and the edge cases that must be handled correctly.
- `docs/ARCHITECTURE.md` — request lifecycle, why single-process, the hot-reload audit.
- `docs/TECH_STACK.md` — the stack, and what's deliberately not used.
- `docs/API_SPEC.md` — every endpoint, request/response/error shapes.
- `docs/IMPLEMENTATION_ROADMAP.md` — the phased build history.
- `docs/VIBECODING_GUIDE.md` — naming conventions, error philosophy, and when to reconsider a self-hosted LiteLLM path instead.

---

## Contributing

This is a small, opinionated codebase by design — read `docs/VIBECODING_GUIDE.md` before proposing architectural changes, and prefer extending the existing patterns (adapter, selection strategy, admin CRUD + audit) over introducing new infrastructure. Run `pytest` and `ruff check` before opening a PR; every feature in this repo shipped with its own test suite and a live-verified demo, and new ones should too.

## License

No license file is currently present in this repository. Treat all rights as reserved until one is added.
