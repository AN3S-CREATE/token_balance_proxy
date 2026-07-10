# TokenBalancer Proxy

A local-first, self-hosted, Dockerized API proxy. Multiple users, agents, or IDE windows connect to one endpoint; the proxy load-balances and rotates across your backend LLM account tokens (OpenAI, xAI/Grok, Groq, local Ollama, ...) to avoid rate limits and give seamless failover.

OpenAI-compatible: point any OpenAI SDK client (Cursor, agents, scripts) at this proxy's `base_url` and it just works.

**Status**: Phase 1 — single-key passthrough. See `docs/IMPLEMENTATION_ROADMAP.md` for what's next (multi-key failover, virtual client keys, local Ollama, admin dashboard).

## Quickstart

```bash
git clone <this-repo>
cd token_balance_proxy
cp .env.example .env
# edit .env: set TOKENBALANCER_BACKEND_API_KEY to a real key,
# and TOKENBALANCER_BACKEND_BASE_URL to your provider (OpenAI/Groq/xAI all work — they share the same wire format)

docker compose up --build
```

Check it's alive:
```bash
curl localhost:8000/health
# {"status": "ok"}
```

Point any OpenAI-compatible client at it. From Cursor: set the OpenAI base URL to `http://localhost:8000/v1` and use any bearer token (virtual-key issuance lands in Phase 3; Phase 1 just checks a token is present).

```bash
curl -N -X POST localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer anything-for-now" \
  -H "Content-Type: application/json" \
  -d '{"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Say hi in 5 words"}], "stream": true}'
```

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
