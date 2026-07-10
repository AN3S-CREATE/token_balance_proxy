# Vibe Coding Guide

## Why this project exists, and why lean-custom over adopting LiteLLM

Before Phase 0 started, we deliberately compared building custom against adopting an existing open-source gateway (LiteLLM, Bifrost, Portkey). LiteLLM in particular is MIT-licensed and covers most of this feature list — virtual keys, multi-key load balancing, retries/fallback, Ollama routing. We chose lean-custom anyway because the actual requirement here is narrower than what those projects optimize for: **one SQLite file you can rsync, zero required external infra (no Postgres/Redis), single-user/small-team scale, Ollama-first.** Adopting LiteLLM would mean fighting its Postgres-centric persistence model for the entire life of the project just to claw back the "one file, easy backup" property that matters most here. See IMPLEMENTATION_ROADMAP.md's "When to reconsider the LiteLLM path" for the specific conditions that would flip this decision — don't relitigate it casually, but don't ignore those signals either if they show up.

## Naming

- Files and modules: lowercase_snake_case, named for what they contain, not how they're used (`adapters/openai_compatible.py`, not `adapters/provider_a.py`).
- Classes: `ProviderAdapter`, `OpenAICompatibleAdapter`, `KeySelector` — nouns, no `Impl`/`Base` suffix soup; the ABC is just named for the concept.
- No cute names. "TokenBalancer" is the project name; internals get literal, boring names.

## Error philosophy

- Every error the client sees is OpenAI-shaped — this project's entire value is being a drop-in replacement, so error shape drift is a bug, not a detail.
- Never swallow an upstream error silently — log it with the request ID, then decide explicitly whether to retry, fail over, or surface it.
- Distinguish "the proxy is broken" from "the provider said no" in logs (different log levels / event names), even though the client-facing shape is similar.
- A full disk or locked DB degrades usage tracking, never request serving. If you're ever tempted to make a usage-tracking write block or crash the request path, stop — that inverts the priority.

## Cursor / iteration workflow

- Every session ends with something curl-able. If a session is about to end without a working demo, that's a signal to descope, not to keep going past a clean stopping point.
- Natural-language iteration is fine and encouraged — describe intent, let implementation follow. But re-read REQUIREMENTS.md before starting a new phase; don't let a conversational tangent quietly expand v1 scope.
- Prefer clear boundaries (adapter interfaces, one file per concern) over cleverness. The person extending this next might be future-you six months removed from this context — optimize for that reader.

## When to propose the LiteLLM pivot mid-build

If, while implementing, custom-proxy work starts feeling like low-leverage boilerplate — especially wrestling with a provider's streaming quirks or per-provider request/response translation that isn't OpenAI-compatible — stop and say so explicitly instead of pushing through silently. Name what's fighting you, and propose self-hosting LiteLLM with a thin wrapper (auth/hooks/Ollama preference/admin views) as a concrete alternative, not a vague "maybe we should reconsider." This is a valid, high-judgment move — treat it as such rather than as giving up.

## Ecosystem context (keep in mind, don't overbuild for it in v1)

This proxy is meant to be a natural extension of the broader local-AI/tooling setup — Geologix agents, NorthStar, Veralogix Smart Mining research, team collaboration (George/Trenton/Sane), local-privacy-first workflows, and audit needs for legal/OSINT work. v1 doesn't build cost-attribution tagging or audit hooks, but the SQLite schema and adapter boundaries should not actively make those harder to add later (e.g., leave room for a `project_tag` column, don't couple usage writes to the request path so an audit hook can't be inserted cleanly).
