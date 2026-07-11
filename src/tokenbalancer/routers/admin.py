import hmac
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel

from tokenbalancer.audit import AuditEvent, query_audit_log
from tokenbalancer.config import get_settings
from tokenbalancer.key_store import BackendKey, KeyStore
from tokenbalancer.selection import STRATEGIES, KeySelector
from tokenbalancer.usage_writer import UsageWriter
from tokenbalancer.virtual_key_store import VirtualKeyStore

router = APIRouter(prefix="/admin", tags=["admin"])


async def require_admin_key(x_admin_key: str | None = Header(default=None)) -> None:
    expected = get_settings().admin_master_key
    if not expected or not x_admin_key or not hmac.compare_digest(x_admin_key, expected):
        raise HTTPException(status_code=401, detail="missing or invalid X-Admin-Key")


def _audit(request: Request, *, action: str, resource_type: str, resource_id: str, details: dict | None = None) -> None:
    """Every mutating admin endpoint calls this after the change succeeds — the
    shared master key has no per-admin identity, so actor_id is left unset;
    action + resource_id is enough to answer "what changed and when" for the
    audit trail (see GET /admin/audit-log)."""
    usage_writer: UsageWriter = request.app.state.usage_writer
    usage_writer.record(
        AuditEvent(
            action=action,
            actor_type="admin",
            resource_type=resource_type,
            resource_id=resource_id,
            request_id=getattr(request.state, "request_id", None),
            details=details,
        )
    )


class BackendKeyCreate(BaseModel):
    id: str | None = None
    provider: str
    label: str
    api_key: str
    base_url: str
    weight: int = 1


class BackendKeyPublic(BaseModel):
    id: str
    provider: str
    label: str
    base_url: str
    enabled: bool
    weight: int
    created_at: str

    @classmethod
    def from_key(cls, key: BackendKey) -> "BackendKeyPublic":
        return cls(
            id=key.id, provider=key.provider, label=key.label, base_url=key.base_url,
            enabled=key.enabled, weight=key.weight, created_at=key.created_at,
        )


@router.post("/backend-keys", dependencies=[Depends(require_admin_key)])
async def create_backend_key(request: Request, body: BackendKeyCreate) -> BackendKeyPublic:
    key_store: KeyStore = request.app.state.key_store
    key = await key_store.create_key(
        key_id=body.id or str(uuid.uuid4()),
        provider=body.provider,
        label=body.label,
        api_key=body.api_key,
        base_url=body.base_url,
        weight=body.weight,
    )
    _audit(
        request, action="backend_key.create", resource_type="backend_key", resource_id=key.id,
        details={"provider": key.provider, "label": key.label, "base_url": key.base_url, "weight": key.weight},
    )
    return BackendKeyPublic.from_key(key)


@router.get("/backend-keys", dependencies=[Depends(require_admin_key)])
async def list_backend_keys(request: Request) -> list[BackendKeyPublic]:
    key_store: KeyStore = request.app.state.key_store
    keys = await key_store.list_keys()
    return [BackendKeyPublic.from_key(key) for key in keys]


@router.delete("/backend-keys/{key_id}", dependencies=[Depends(require_admin_key)])
async def delete_backend_key(request: Request, key_id: str) -> dict:
    key_store: KeyStore = request.app.state.key_store
    await key_store.delete_key(key_id)
    _audit(request, action="backend_key.delete", resource_type="backend_key", resource_id=key_id)
    return {"deleted": key_id}


@router.get("/backend-keys/usage", dependencies=[Depends(require_admin_key)])
async def backend_keys_usage(request: Request) -> list[dict]:
    key_store: KeyStore = request.app.state.key_store
    return await key_store.usage_snapshot()


class SelectionStrategyUpdate(BaseModel):
    strategy: str


@router.get("/selection-strategy", dependencies=[Depends(require_admin_key)])
async def get_selection_strategy(request: Request) -> dict:
    selector: KeySelector = request.app.state.key_selector
    return {"strategy": selector.strategy_name}


@router.put("/selection-strategy", dependencies=[Depends(require_admin_key)])
async def set_selection_strategy(request: Request, body: SelectionStrategyUpdate) -> dict:
    """Changes take effect on the very next key selection — no restart needed.
    This is process-local only: it does not persist, so a restart reverts to
    whatever TOKENBALANCER_SELECTION_STRATEGY is set to (see ARCHITECTURE.md)."""
    strategy_cls = STRATEGIES.get(body.strategy)
    if strategy_cls is None:
        raise HTTPException(
            status_code=400,
            detail=f"unknown strategy '{body.strategy}', must be one of {sorted(STRATEGIES)}",
        )
    selector: KeySelector = request.app.state.key_selector
    selector.set_strategy(strategy_cls())
    _audit(request, action="selection_strategy.update", resource_type="selection_strategy", resource_id=body.strategy)
    return {"strategy": body.strategy}


class VirtualKeyCreate(BaseModel):
    label: str
    owner: str | None = None
    project_tag: str | None = None
    rate_limit_per_min: int = 60


class VirtualKeyCreated(BaseModel):
    id: str
    key: str
    label: str
    owner: str | None
    project_tag: str | None
    rate_limit_per_min: int
    enabled: bool
    created_at: str


@router.post("/virtual-keys", dependencies=[Depends(require_admin_key)])
async def create_virtual_key(request: Request, body: VirtualKeyCreate) -> VirtualKeyCreated:
    """The returned `key` is shown once, here, and never again — only its hash is stored."""
    store: VirtualKeyStore = request.app.state.virtual_key_store
    key, token = await store.create_key(
        label=body.label, owner=body.owner, project_tag=body.project_tag,
        rate_limit_per_min=body.rate_limit_per_min,
    )
    _audit(
        request, action="virtual_key.create", resource_type="virtual_key", resource_id=key.id,
        details={
            "label": key.label, "owner": key.owner, "project_tag": key.project_tag,
            "rate_limit_per_min": key.rate_limit_per_min,
        },
    )
    return VirtualKeyCreated(
        id=key.id, key=token, label=key.label, owner=key.owner, project_tag=key.project_tag,
        rate_limit_per_min=key.rate_limit_per_min, enabled=key.enabled, created_at=key.created_at,
    )


@router.get("/virtual-keys", dependencies=[Depends(require_admin_key)])
async def list_virtual_keys(request: Request) -> list[dict]:
    store: VirtualKeyStore = request.app.state.virtual_key_store
    return await store.usage_snapshot()


@router.get("/usage-by-project", dependencies=[Depends(require_admin_key)])
async def usage_by_project(request: Request) -> list[dict]:
    """Volume-based cost attribution rollup: every virtual key's usage, summed
    by project_tag. Untagged keys are grouped under "(untagged)" rather than
    dropped. This is request/token volume, not a dollar figure — there's no
    per-model/provider pricing table backing it."""
    store: VirtualKeyStore = request.app.state.virtual_key_store
    return await store.usage_by_project_tag()


class VirtualKeyUpdate(BaseModel):
    label: str | None = None
    owner: str | None = None
    project_tag: str | None = None
    rate_limit_per_min: int | None = None
    enabled: bool | None = None


class VirtualKeyPublic(BaseModel):
    id: str
    label: str
    owner: str | None
    project_tag: str | None
    rate_limit_per_min: int
    enabled: bool
    created_at: str


@router.patch("/virtual-keys/{key_id}", dependencies=[Depends(require_admin_key)])
async def update_virtual_key(request: Request, key_id: str, body: VirtualKeyUpdate) -> VirtualKeyPublic:
    """Edits label/owner/project_tag/rate limit/enabled in place — the token itself
    never changes, and the change takes effect on the client's very next request
    (the in-memory auth cache is refreshed as part of this call). Setting
    `enabled: false` is a soft revoke: unlike DELETE, it can be undone without
    the client needing a new key."""
    store: VirtualKeyStore = request.app.state.virtual_key_store
    # exclude_unset (not exclude_none): a field explicitly sent as `null` — e.g.
    # {"owner": null} to clear it — must still reach update_key as None, not be
    # dropped. Only fields absent from the request body are omitted here.
    changes = body.model_dump(exclude_unset=True)
    updated = await store.update_key(key_id, **changes)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"virtual key '{key_id}' not found")
    _audit(request, action="virtual_key.update", resource_type="virtual_key", resource_id=key_id, details=changes)
    return VirtualKeyPublic(
        id=updated.id, label=updated.label, owner=updated.owner, project_tag=updated.project_tag,
        rate_limit_per_min=updated.rate_limit_per_min, enabled=updated.enabled, created_at=updated.created_at,
    )


@router.delete("/virtual-keys/{key_id}", dependencies=[Depends(require_admin_key)])
async def delete_virtual_key(request: Request, key_id: str) -> dict:
    store: VirtualKeyStore = request.app.state.virtual_key_store
    await store.delete_key(key_id)
    _audit(request, action="virtual_key.delete", resource_type="virtual_key", resource_id=key_id)
    return {"deleted": key_id}


@router.get("/audit-log", dependencies=[Depends(require_admin_key)])
async def get_audit_log(
    request: Request,
    limit: int = 100,
    offset: int = 0,
    action: str | None = None,
    actor_id: str | None = None,
) -> list[dict]:
    """Newest-first: every mutating admin action and every client-facing chat
    completion outcome, redacted at write time. `action` and `actor_id` are
    exact-match filters, e.g. `?action=chat.completion&actor_id=<virtual-key-id>`."""
    settings = get_settings()
    limit = max(1, min(limit, 500))
    offset = max(0, offset)
    return await query_audit_log(settings.db_path, limit=limit, offset=offset, action=action, actor_id=actor_id)
