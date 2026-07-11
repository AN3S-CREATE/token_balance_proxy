import hashlib
import secrets
import uuid
from dataclasses import dataclass

from tokenbalancer.db import get_connection

TOKEN_PREFIX = "tb-"

_UNSET = object()  # distinguishes "field omitted" from "field explicitly set to None"


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _generate_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


@dataclass
class VirtualKey:
    id: str
    key_hash: str
    label: str
    owner: str | None
    project_tag: str | None
    rate_limit_per_min: int
    enabled: bool
    created_at: str


class VirtualKeyStore:
    """SQLite-backed virtual client keys, with an in-memory hash->key cache for auth.

    Every chat completion checks a virtual key, so that lookup has to be fast
    and can't cost a DB round trip per request — the cache is the hot path
    (see docs/ARCHITECTURE.md); SQLite is the source of truth for admin CRUD
    and survives restarts. The cache is kept in sync on every create/delete,
    so there's no separate invalidation step to remember.

    Keys are never stored in plaintext — only a SHA-256 hash. The plaintext
    token is returned once, at creation, and never again.
    """

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._cache: dict[str, VirtualKey] = {}  # key_hash -> VirtualKey

    async def load_cache(self) -> None:
        keys = await self._list_from_db()
        self._cache = {key.key_hash: key for key in keys}

    def get_by_token(self, token: str) -> VirtualKey | None:
        """Pure in-memory lookup — no I/O, safe to call on every request."""
        return self._cache.get(_hash_token(token))

    async def create_key(
        self, *, label: str, owner: str | None, rate_limit_per_min: int, project_tag: str | None = None
    ) -> tuple[VirtualKey, str]:
        token = _generate_token()
        key = VirtualKey(
            id=str(uuid.uuid4()),
            key_hash=_hash_token(token),
            label=label,
            owner=owner,
            project_tag=project_tag,
            rate_limit_per_min=rate_limit_per_min,
            enabled=True,
            created_at="",
        )
        conn = await get_connection(self._db_path)
        try:
            await conn.execute(
                """
                INSERT INTO virtual_keys (id, key_hash, label, owner, project_tag, rate_limit_per_min, enabled)
                VALUES (?, ?, ?, ?, ?, ?, 1)
                """,
                (key.id, key.key_hash, key.label, key.owner, key.project_tag, key.rate_limit_per_min),
            )
            await conn.execute("INSERT OR IGNORE INTO virtual_key_usage (virtual_key_id) VALUES (?)", (key.id,))
            await conn.commit()
        finally:
            await conn.close()

        stored = await self._get_from_db(key.id)
        assert stored is not None
        self._cache[stored.key_hash] = stored
        return stored, token

    async def list_keys(self) -> list[VirtualKey]:
        return await self._list_from_db()

    async def update_key(
        self,
        key_id: str,
        *,
        label: str | None = _UNSET,
        owner: str | None = _UNSET,
        project_tag: str | None = _UNSET,
        rate_limit_per_min: int | None = _UNSET,
        enabled: bool | None = _UNSET,
    ) -> VirtualKey | None:
        """Edit an existing key's metadata/limits/enabled state in place — the token
        itself never changes. This is the actual hot-reload path for virtual keys:
        before this, the only way to change a client's rate limit was to delete and
        recreate the key, which issues a new token and breaks that client.

        Omit a parameter (or leave it at its _UNSET default) to leave that field
        alone. Passing `owner=None` explicitly clears it — that's why _UNSET, not
        None, is the "leave as-is" sentinel: `owner` (and `project_tag`) are
        themselves nullable fields, so None has to be a meaningful value a caller
        can set.
        """
        existing = await self._get_from_db(key_id)
        if existing is None:
            return None

        new_label = existing.label if label is _UNSET else label
        new_owner = existing.owner if owner is _UNSET else owner
        new_project_tag = existing.project_tag if project_tag is _UNSET else project_tag
        new_rate_limit = existing.rate_limit_per_min if rate_limit_per_min is _UNSET else rate_limit_per_min
        new_enabled = existing.enabled if enabled is _UNSET else enabled

        conn = await get_connection(self._db_path)
        try:
            await conn.execute(
                """
                UPDATE virtual_keys
                SET label = ?, owner = ?, project_tag = ?, rate_limit_per_min = ?, enabled = ?
                WHERE id = ?
                """,
                (new_label, new_owner, new_project_tag, new_rate_limit, 1 if new_enabled else 0, key_id),
            )
            await conn.commit()
        finally:
            await conn.close()

        # Built in memory rather than re-read from the DB: avoids both a redundant
        # round trip and a race where a concurrent delete between the UPDATE and a
        # SELECT would otherwise turn into a crash instead of a clean result.
        updated = VirtualKey(
            id=existing.id,
            key_hash=existing.key_hash,
            label=new_label,
            owner=new_owner,
            project_tag=new_project_tag,
            rate_limit_per_min=new_rate_limit,
            enabled=new_enabled,
            created_at=existing.created_at,
        )
        self._cache[updated.key_hash] = updated
        return updated

    async def delete_key(self, key_id: str) -> None:
        conn = await get_connection(self._db_path)
        try:
            await conn.execute("DELETE FROM virtual_keys WHERE id = ?", (key_id,))
            await conn.commit()
        finally:
            await conn.close()
        self._cache = {h: k for h, k in self._cache.items() if k.id != key_id}

    async def usage_snapshot(self) -> list[dict]:
        conn = await get_connection(self._db_path)
        try:
            rows = await conn.execute_fetchall(
                """
                SELECT vk.id, vk.label, vk.owner, vk.project_tag, vk.rate_limit_per_min, vk.enabled,
                       u.requests, u.tokens, u.last_used_at
                FROM virtual_keys vk
                LEFT JOIN virtual_key_usage u ON u.virtual_key_id = vk.id
                ORDER BY vk.created_at
                """
            )
        finally:
            await conn.close()
        return [dict(row) for row in rows]

    async def usage_by_project_tag(self) -> list[dict]:
        """Rolls up usage across every virtual key sharing the same project_tag —
        e.g. several team members' keys all tagged "veralogix-smart-mining" show
        up as one row. This is volume-based (requests/tokens), not a dollar cost:
        actual $ cost attribution would need a per-model/provider pricing table,
        which is a materially bigger feature than what's tracked here.
        Untagged keys are grouped together under "(untagged)" rather than
        silently dropped, so nothing falls off the rollup."""
        conn = await get_connection(self._db_path)
        try:
            rows = await conn.execute_fetchall(
                """
                SELECT COALESCE(vk.project_tag, '(untagged)') AS project_tag,
                       COUNT(DISTINCT vk.id) AS virtual_keys,
                       COALESCE(SUM(u.requests), 0) AS requests,
                       COALESCE(SUM(u.tokens), 0) AS tokens,
                       MAX(u.last_used_at) AS last_used_at
                FROM virtual_keys vk
                LEFT JOIN virtual_key_usage u ON u.virtual_key_id = vk.id
                GROUP BY COALESCE(vk.project_tag, '(untagged)')
                ORDER BY requests DESC
                """
            )
        finally:
            await conn.close()
        return [dict(row) for row in rows]

    async def _list_from_db(self) -> list[VirtualKey]:
        conn = await get_connection(self._db_path)
        try:
            rows = await conn.execute_fetchall("SELECT * FROM virtual_keys ORDER BY created_at")
        finally:
            await conn.close()
        return [self._row_to_key(row) for row in rows]

    async def _get_from_db(self, key_id: str) -> VirtualKey | None:
        conn = await get_connection(self._db_path)
        try:
            cursor = await conn.execute("SELECT * FROM virtual_keys WHERE id = ?", (key_id,))
            row = await cursor.fetchone()
        finally:
            await conn.close()
        return self._row_to_key(row) if row else None

    @staticmethod
    def _row_to_key(row) -> VirtualKey:
        return VirtualKey(
            id=row["id"],
            key_hash=row["key_hash"],
            label=row["label"],
            owner=row["owner"],
            project_tag=row["project_tag"],
            rate_limit_per_min=row["rate_limit_per_min"],
            enabled=bool(row["enabled"]),
            created_at=row["created_at"],
        )
