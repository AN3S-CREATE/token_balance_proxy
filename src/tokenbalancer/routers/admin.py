import hmac
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel

from tokenbalancer.config import get_settings
from tokenbalancer.key_store import BackendKey, KeyStore
from tokenbalancer.virtual_key_store import VirtualKeyStore

router = APIRouter(prefix="/admin", tags=["admin"])


async def require_admin_key(x_admin_key: str | None = Header(default=None)) -> None:
    expected = get_settings().admin_master_key
    if not expected or not x_admin_key or not hmac.compare_digest(x_admin_key, expected):
        raise HTTPException(status_code=401, detail="missing or invalid X-Admin-Key")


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
    return {"deleted": key_id}


@router.get("/backend-keys/usage", dependencies=[Depends(require_admin_key)])
async def backend_keys_usage(request: Request) -> list[dict]:
    key_store: KeyStore = request.app.state.key_store
    return await key_store.usage_snapshot()


class VirtualKeyCreate(BaseModel):
    label: str
    owner: str | None = None
    rate_limit_per_min: int = 60


class VirtualKeyCreated(BaseModel):
    id: str
    key: str
    label: str
    owner: str | None
    rate_limit_per_min: int
    enabled: bool
    created_at: str


@router.post("/virtual-keys", dependencies=[Depends(require_admin_key)])
async def create_virtual_key(request: Request, body: VirtualKeyCreate) -> VirtualKeyCreated:
    """The returned `key` is shown once, here, and never again — only its hash is stored."""
    store: VirtualKeyStore = request.app.state.virtual_key_store
    key, token = await store.create_key(
        label=body.label, owner=body.owner, rate_limit_per_min=body.rate_limit_per_min
    )
    return VirtualKeyCreated(
        id=key.id, key=token, label=key.label, owner=key.owner,
        rate_limit_per_min=key.rate_limit_per_min, enabled=key.enabled, created_at=key.created_at,
    )


@router.get("/virtual-keys", dependencies=[Depends(require_admin_key)])
async def list_virtual_keys(request: Request) -> list[dict]:
    store: VirtualKeyStore = request.app.state.virtual_key_store
    return await store.usage_snapshot()


@router.delete("/virtual-keys/{key_id}", dependencies=[Depends(require_admin_key)])
async def delete_virtual_key(request: Request, key_id: str) -> dict:
    store: VirtualKeyStore = request.app.state.virtual_key_store
    await store.delete_key(key_id)
    return {"deleted": key_id}
