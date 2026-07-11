import asyncio
from dataclasses import dataclass

from tokenbalancer.audit import AuditEvent, write_audit_event
from tokenbalancer.db import get_connection
from tokenbalancer.logging import get_logger

logger = get_logger(__name__)

_SENTINEL = None


@dataclass
class BackendUsageEvent:
    backend_key_id: str
    success: bool
    tokens_in: int | None = None
    tokens_out: int | None = None


@dataclass
class VirtualKeyUsageEvent:
    virtual_key_id: str
    tokens: int | None = None


# Kept as an alias: this is the name existing call sites already import.
UsageEvent = BackendUsageEvent


class UsageWriter:
    """Single background writer for all usage accounting (backend keys and virtual keys
    alike) and the audit trail (audit.py) — one queue, one connection, one task, so
    there's never more than one writer touching SQLite at a time.

    record() is synchronous and never awaited on the request path — it just
    drops an event on a queue. If the DB is locked or the disk is full, the
    background task logs and drops the write; request serving is never
    affected by usage-tracking or audit-logging failures. That's a deliberate
    tradeoff for a local-first tool, not a compliance-grade guarantee — see
    REQUIREMENTS.md.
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

    async def flush(self) -> None:
        """Blocks until every event enqueued before this call has been written
        (or dropped-and-logged, on a write failure) — useful for read-after-write
        in tests and admin tooling, without giving up record()'s fire-and-forget
        nature on the request path."""
        await self._queue.join()

    def record(self, event: BackendUsageEvent | VirtualKeyUsageEvent | AuditEvent) -> None:
        self._queue.put_nowait(event)

    async def _run(self) -> None:
        conn = await get_connection(self._db_path)
        try:
            while True:
                event = await self._queue.get()
                if event is _SENTINEL:
                    self._queue.task_done()
                    break
                try:
                    if isinstance(event, BackendUsageEvent):
                        await self._write_backend(conn, event)
                    elif isinstance(event, VirtualKeyUsageEvent):
                        await self._write_virtual(conn, event)
                    else:
                        await write_audit_event(conn, event)
                    await conn.commit()
                except Exception:
                    logger.exception("usage_write_failed", usage_event=repr(event))
                finally:
                    self._queue.task_done()
        finally:
            await conn.close()

    @staticmethod
    async def _write_backend(conn, event: BackendUsageEvent) -> None:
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

    @staticmethod
    async def _write_virtual(conn, event: VirtualKeyUsageEvent) -> None:
        await conn.execute(
            """
            INSERT INTO virtual_key_usage (virtual_key_id, requests, tokens, last_used_at)
            VALUES (?, 1, ?, datetime('now'))
            ON CONFLICT(virtual_key_id) DO UPDATE SET
                requests = requests + 1,
                tokens = tokens + excluded.tokens,
                last_used_at = excluded.last_used_at
            """,
            (event.virtual_key_id, event.tokens or 0),
        )
