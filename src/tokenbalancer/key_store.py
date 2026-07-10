import json
import uuid
from dataclasses import dataclass

from cryptography.fernet import Fernet

from tokenbalancer.config import Settings
from tokenbalancer.db import get_connection
from tokenbalancer.logging import get_logger

logger = get_logger(__name__)


@dataclass
class BackendKey:
    id: str
    provider: str
    label: str
    api_key: str
    base_url: str
    enabled: bool
    weight: int
    created_at: str


class KeyStore:
    """SQLite-backed backend key registry. One row per backend account/key.

    api_key is encrypted at rest with the Fernet instance passed in (see
    encryption.py) — the plaintext only ever exists in memory, for the
    duration of an outbound call to that backend.
    """

    def __init__(self, db_path: str, fernet: Fernet) -> None:
        self._db_path = db_path
        self._fernet = fernet

    def _encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def _decrypt(self, ciphertext: str) -> str:
        return self._fernet.decrypt(ciphertext.encode()).decode()

    async def seed_from_settings(self, settings: Settings) -> None:
        """First-run convenience: if the table is empty, populate it from .env
        so a fresh checkout works with nothing but a .env file. Never touches
        an already-seeded table — once keys exist, manage them via the admin API."""
        if await self.list_keys():
            return

        seeds: list[dict] = []
        if settings.backend_keys_json:
            try:
                seeds = json.loads(settings.backend_keys_json)
            except json.JSONDecodeError:
                logger.warning("invalid_backend_keys_json", reason="failed to parse TOKENBALANCER_BACKEND_KEYS_JSON")
        elif settings.backend_api_key:
            seeds = [
                {
                    "id": "default",
                    "provider": settings.backend_provider,
                    "label": "default (from .env)",
                    "api_key": settings.backend_api_key,
                    "base_url": settings.backend_base_url,
                }
            ]

        if settings.ollama_enabled:
            seeds.append(
                {
                    "id": "ollama-local",
                    "provider": "ollama",
                    "label": "Local Ollama",
                    "api_key": "not-required",
                    "base_url": settings.ollama_base_url,
                }
            )

        for seed in seeds:
            await self.create_key(
                key_id=seed.get("id") or str(uuid.uuid4()),
                provider=seed["provider"],
                label=seed.get("label", seed.get("id", seed["provider"])),
                api_key=seed["api_key"],
                base_url=seed["base_url"],
                weight=seed.get("weight", 1),
            )

    async def create_key(
        self, *, key_id: str, provider: str, label: str, api_key: str, base_url: str, weight: int = 1
    ) -> BackendKey:
        try:
            weight = max(1, int(weight))
        except (TypeError, ValueError):
            weight = 1
        conn = await get_connection(self._db_path)
        try:
            await conn.execute(
                """
                INSERT INTO backend_keys (id, provider, label, api_key, base_url, weight, enabled)
                VALUES (?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(id) DO UPDATE SET
                    provider = excluded.provider,
                    label = excluded.label,
                    api_key = excluded.api_key,
                    base_url = excluded.base_url,
                    weight = excluded.weight
                """,
                (key_id, provider, label, self._encrypt(api_key), base_url, weight),
            )
            await conn.execute(
                "INSERT OR IGNORE INTO backend_key_usage (backend_key_id) VALUES (?)", (key_id,)
            )
            await conn.commit()
        finally:
            await conn.close()
        key = await self.get_key(key_id)
        assert key is not None
        return key

    async def list_keys(self, *, enabled_only: bool = False) -> list[BackendKey]:
        conn = await get_connection(self._db_path)
        try:
            query = "SELECT * FROM backend_keys"
            if enabled_only:
                query += " WHERE enabled = 1"
            query += " ORDER BY created_at"
            rows = await conn.execute_fetchall(query)
        finally:
            await conn.close()
        return [self._row_to_key(row) for row in rows]

    async def get_key(self, key_id: str) -> BackendKey | None:
        conn = await get_connection(self._db_path)
        try:
            cursor = await conn.execute("SELECT * FROM backend_keys WHERE id = ?", (key_id,))
            row = await cursor.fetchone()
        finally:
            await conn.close()
        return self._row_to_key(row) if row else None

    async def delete_key(self, key_id: str) -> None:
        conn = await get_connection(self._db_path)
        try:
            await conn.execute("DELETE FROM backend_keys WHERE id = ?", (key_id,))
            await conn.commit()
        finally:
            await conn.close()

    async def usage_snapshot(self) -> list[dict]:
        conn = await get_connection(self._db_path)
        try:
            rows = await conn.execute_fetchall(
                """
                SELECT bk.id, bk.provider, bk.label, bk.enabled, bk.weight,
                       u.requests, u.tokens_in, u.tokens_out, u.errors, u.last_used_at
                FROM backend_keys bk
                LEFT JOIN backend_key_usage u ON u.backend_key_id = bk.id
                ORDER BY bk.created_at
                """
            )
        finally:
            await conn.close()
        return [dict(row) for row in rows]

    def _row_to_key(self, row) -> BackendKey:
        return BackendKey(
            id=row["id"],
            provider=row["provider"],
            label=row["label"],
            api_key=self._decrypt(row["api_key"]),
            base_url=row["base_url"],
            enabled=bool(row["enabled"]),
            weight=row["weight"],
            created_at=row["created_at"],
        )
