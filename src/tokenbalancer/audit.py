import json
import uuid
from dataclasses import dataclass

from tokenbalancer.db import get_connection
from tokenbalancer.logging import redact


@dataclass
class AuditEvent:
    """One row of the audit trail: a mutating admin action or a client-facing
    chat completion outcome. `details` is redacted (same field-name rules as
    the structured logs) before it's serialized, so it's safe to pass raw
    request/response metadata through — just never put a virtual key's
    plaintext token or a backend api_key in it in the first place, since
    redaction is a safety net here, not the only line of defense.
    """

    action: str
    actor_type: str
    actor_id: str | None = None
    resource_type: str | None = None
    resource_id: str | None = None
    outcome: str = "success"
    status_code: int | None = None
    request_id: str | None = None
    details: dict | None = None


async def write_audit_event(conn, event: AuditEvent) -> None:
    await conn.execute(
        """
        INSERT INTO audit_log
            (id, request_id, actor_type, actor_id, action, resource_type, resource_id, outcome, status_code, details)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(uuid.uuid4()),
            event.request_id,
            event.actor_type,
            event.actor_id,
            event.action,
            event.resource_type,
            event.resource_id,
            event.outcome,
            event.status_code,
            json.dumps(redact(event.details), sort_keys=True) if event.details else None,
        ),
    )


async def query_audit_log(
    db_path: str,
    *,
    limit: int = 100,
    offset: int = 0,
    action: str | None = None,
    actor_id: str | None = None,
) -> list[dict]:
    """Newest-first audit trail, optionally filtered by action or actor. Every
    entry here was already redacted at write time (see write_audit_event)."""
    conn = await get_connection(db_path)
    try:
        clauses = []
        params: list = []
        if action is not None:
            clauses.append("action = ?")
            params.append(action)
        if actor_id is not None:
            clauses.append("actor_id = ?")
            params.append(actor_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.extend([limit, offset])
        # rowid, not id (a random UUID unrelated to insertion order), breaks ties
        # between rows that land in the same millisecond.
        rows = await conn.execute_fetchall(
            f"SELECT * FROM audit_log {where} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
            params,
        )
    finally:
        await conn.close()

    results = []
    for row in rows:
        entry = dict(row)
        if entry.get("details"):
            entry["details"] = json.loads(entry["details"])
        results.append(entry)
    return results
