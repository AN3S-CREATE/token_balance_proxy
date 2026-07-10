import asyncio
from dataclasses import dataclass

from tokenbalancer.db import get_connection
from tokenbalancer.logging import get_logger

logger = get_logger(__name__)

_SENTINEL = None


@dataclass
class UsageEvent:
    backend_key_id: str
    success: bool
    tokens_in: int | None = None
    tokens_out: int | None = None


class UsageWriter:
    """Single background writer for all usage accounting.

    record() is synchronous and never awaited on the request path — it just
    drops an event on a queue. If the DB is locked or the disk is full, the
    background task logs and drops the write; request serving is never
    affected by usage-tracking failures.
    """

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._queue: asyncio.Queue = asyncio.Queue()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        await self._queue.put(_SENTINEL)
        if self._task:
            await self._task

    def record(self, event: UsageEvent) -> None:
        self._queue.put_nowait(event)

    async def _run(self) -> None:
        conn = await get_connection(self._db_path)
        try:
            while True:
                event = await self._queue.get()
                if event is _SENTINEL:
                    break
                try:
                    await self._write(conn, event)
                    await conn.commit()
                except Exception:
                    logger.exception("usage_write_failed", backend_key_id=event.backend_key_id)
        finally:
            await conn.close()

    @staticmethod
    async def _write(conn, event: UsageEvent) -> None:
        await conn.execute(
            """
            INSERT INTO backend_key_usage (backend_key_id, requests, tokens_in, tokens_out, errors, last_used_at)
            VALUES (?, 1, ?, ?, ?, datetime('now'))
            ON CONFLICT(backend_key_id) DO UPDATE SET
                requests = requests + 1,
                tokens_in = tokens_in + excluded.tokens_in,
                tokens_out = tokens_out + excluded.tokens_out,
                errors = errors + excluded.errors,
                last_used_at = excluded.last_used_at
            """,
            (
                event.backend_key_id,
                event.tokens_in or 0,
                event.tokens_out or 0,
                0 if event.success else 1,
            ),
        )
