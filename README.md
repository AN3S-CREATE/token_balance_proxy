# TokenBalancer Proxy

A local-first, self-hosted, Dockerized API proxy. Multiple users, agents, or IDE windows connect to one endpoint; the proxy load-balances and rotates across your backend LLM account tokens (OpenAI, xAI/Grok, Groq, local Ollama, ...) to avoid rate limits and give seamless failover.

OpenAI-compatible: point any OpenAI SDK client (Cursor, agents, scripts) at this proxy's `base_url` and it just works.

**Status**: Phase 4 (v1 complete) — local Ollama integration on top of Phases 1-3 (multi-key failover, virtual client keys, per-client rate limiting). See `docs/IMPLEMENTATION_ROADMAP.md` for the post-v1 backlog.

## Quickstart

```bash
git clone <this-repo>
cd token_balance_proxy
cp .env.example .env
# edit .env: either set TOKENBALANCER_BACKEND_KEYS_JSON for multiple accounts,
# or just TOKENBALANCER_BACKEND_API_KEY/BASE_URL for a single one to start
# (OpenAI/Groq/xAI all work — they share the same wire format)

docker compose up --build
```

Check it's alive:
```bash
curl localhost:8000/health
# {"status": "ok"}
```

Issue a virtual key for each user/agent/IDE window, then point them at the proxy with it. From Cursor: set the OpenAI base URL to `http://localhost:8000/v1` and use the issued key as the bearer token.

```bash
curl -X POST localhost:8000/admin/virtual-keys -H "X-Admin-Key: change-me" -H "Content-Type: application/json" \
  -d '{"label": "Cursor - laptop", "owner": "you", "project_tag": "veralogix-smart-mining", "rate_limit_per_min": 60}'
# -> {"key": "tb-...", ...}  the key is shown once, here, and never again

curl -N -X POST localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer tb-..." \
  -H "Content-Type: application/json" \
  -d '{"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Say hi in 5 words"}], "stream": true}'
```

Manage backend keys and watch usage live through the admin API (`X-Admin-Key` from `TOKENBALANCER_ADMIN_MASTER_KEY`):

```bash
curl localhost:8000/admin/backend-keys/usage -H "X-Admin-Key: change-me"
curl localhost:8000/admin/virtual-keys -H "X-Admin-Key: change-me"

curl -X POST localhost:8000/admin/backend-keys -H "X-Admin-Key: change-me" -H "Content-Type: application/json" \
  -d '{"provider": "openai", "label": "second account", "api_key": "sk-...", "base_url": "https://api.openai.com/v1"}'
```

If one backend key hits a rate limit, the proxy automatically retries the same request against another configured key — the client never sees the failure (a 429/5xx surfaces to the client only once every configured key has been tried, or is already cooling down from a recent failure). Separately, each virtual key has its own per-minute rate limit — one client hitting theirs never affects another client's requests.

Tag virtual keys with a `project_tag` to see usage rolled up per project across everyone's keys — useful once a project has more than one contributor:

```bash
curl localhost:8000/admin/usage-by-project -H "X-Admin-Key: change-me"
# -> [{"project_tag": "veralogix-smart-mining", "virtual_keys": 3, "requests": 412, "tokens": 88031, ...}, ...]
```

This is request/token volume, not a dollar figure — there's no per-model pricing table behind it.

Every admin change and every client-facing chat completion outcome is written to a redacted audit trail — useful for legal/OSINT-style "who did what, when":

```bash
curl "localhost:8000/admin/audit-log?limit=20" -H "X-Admin-Key: change-me"
# -> [{"action": "chat.completion", "actor_type": "virtual_key", "actor_id": "...", "resource_id": "gpt-4o-mini", "outcome": "success", "status_code": 200, "created_at": "...", ...}, ...]
```

It's metadata only (who/what/when/outcome) — never prompt or response content — and filterable by `action`/`actor_id`.

### Local Ollama

If you have [Ollama](https://ollama.com) running on your host machine, it's already wired up — a zero-cost, keyless backend key is seeded automatically (`TOKENBALANCER_OLLAMA_ENABLED=true` by default). Route to it with the `ollama/` prefix:

```bash
curl -X POST localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer tb-..." -H "Content-Type: application/json" \
  -d '{"model": "ollama/llama3", "messages": [{"role": "user", "content": "hi"}]}'
```

Ollama keys and cost-bearing provider keys are always kept in separate pools — a request for `ollama/llama3` only ever considers Ollama backend keys, never accidentally falls back to a paid one (or vice versa). The usage dashboard (`/admin/backend-keys/usage`) shows the Ollama key's request count right alongside your paid keys, so the cost-bearing vs. zero-cost split is visible at a glance.

If you already had backend keys configured before upgrading, the Ollama auto-seed won't retroactively add itself (seeding only ever runs once, against an empty table) — add it yourself: `curl -X POST localhost:8000/admin/backend-keys -H "X-Admin-Key: ..." -d '{"provider": "ollama", "label": "Local Ollama", "api_key": "not-required", "base_url": "http://host.docker.internal:11434/v1"}'`.

## Docs

Read these in order before making changes:

- `docs/REQUIREMENTS.md` — what v1 must do, and the edge cases that must be handled correctly.
- `docs/ARCHITECTURE.md` — request lifecycle, why single-process, the adapter pattern.
- `docs/TECH_STACK.md` — the stack, and what's deliberately not used.
- `docs/API_SPEC.md` — every endpoint, request/response/error shapes.
- `docs/IMPLEMENTATION_ROADMAP.md` — the phased build plan; follow it strictly.
- `docs/VIBECODING_GUIDE.md` — naming, error philosophy, and when to reconsider building custom vs. self-hosting LiteLLM.

## Development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

`docker compose up` mounts `./src` into the container and runs Uvicorn with `--reload`, so local edits take effect without a rebuild.

## Design decisions worth knowing up front

- **One SQLite file** (`data/tokenbalancer.db`), not Postgres/Redis — easy to back up with a plain `rsync`. This is why we didn't just adopt LiteLLM (see `docs/VIBECODING_GUIDE.md`).
- **Single Uvicorn worker, by design** — the key-selection and rate-limit state live in process memory for hot-path speed; running multiple workers would give each an inconsistent view of backend load. See `docs/ARCHITECTURE.md`.
- **Backend keys are encrypted at rest** — if you don't set `TOKENBALANCER_ENCRYPTION_KEY`, a key is generated and saved to `data/encryption.key` on first run. Back that file up alongside the database; losing it makes every stored backend key unrecoverable (you'd need to re-add them via the admin API).
