import json

import httpx
import pytest

from tokenbalancer.audit import AuditEvent, query_audit_log
from tokenbalancer.db import init_db
from tokenbalancer.main import create_app
from tokenbalancer.usage_writer import UsageWriter

ADMIN_HEADERS = {"X-Admin-Key": "test-admin-key"}


async def _clear_non_ollama_backend_keys(client: httpx.AsyncClient) -> None:
    """Tests share one process-wide Settings/db (see conftest.py's module-level
    TOKENBALANCER_DB_PATH), so a "default" openai key seeded from .env or left
    behind by an earlier test may already exist. Chat-completion audit tests
    that care which backend key gets picked clear the non-ollama pool first."""
    existing = await client.get("/admin/backend-keys", headers=ADMIN_HEADERS)
    for key in existing.json():
        if key["provider"] != "ollama":
            await client.delete(f"/admin/backend-keys/{key['id']}", headers=ADMIN_HEADERS)


@pytest.mark.asyncio
async def test_write_audit_event_redacts_sensitive_detail_fields(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)

    writer = UsageWriter(db_path)
    writer.start()
    writer.record(
        AuditEvent(
            action="backend_key.create",
            actor_type="admin",
            resource_type="backend_key",
            resource_id="k1",
            details={"label": "my key", "api_key": "sk-super-secret"},
        )
    )
    await writer.stop()

    rows = await query_audit_log(db_path)
    assert len(rows) == 1
    assert rows[0]["action"] == "backend_key.create"
    assert rows[0]["actor_type"] == "admin"
    assert rows[0]["details"]["label"] == "my key"
    assert rows[0]["details"]["api_key"] == "***redacted***"


@pytest.mark.asyncio
async def test_query_audit_log_filters_by_action_and_actor_id(tmp_path):
    db_path = str(tmp_path / "test.db")
    await init_db(db_path)

    writer = UsageWriter(db_path)
    writer.start()
    writer.record(AuditEvent(action="chat.completion", actor_type="virtual_key", actor_id="vk-1"))
    writer.record(AuditEvent(action="chat.completion", actor_type="virtual_key", actor_id="vk-2"))
    writer.record(AuditEvent(action="virtual_key.delete", actor_type="admin", resource_id="vk-2"))
    await writer.stop()

    only_vk1 = await query_audit_log(db_path, actor_id="vk-1")
    assert len(only_vk1) == 1
    assert only_vk1[0]["actor_id"] == "vk-1"

    only_deletes = await query_audit_log(db_path, action="virtual_key.delete")
    assert len(only_deletes) == 1
    assert only_deletes[0]["resource_id"] == "vk-2"


@pytest.mark.asyncio
async def test_backend_key_create_and_delete_are_audited_without_leaking_the_key():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            created = await client.post(
                "/admin/backend-keys", headers=ADMIN_HEADERS,
                json={"provider": "openai", "label": "acct-1", "api_key": "sk-secret-value", "base_url": "http://x"},
            )
            key_id = created.json()["id"]
            await client.delete(f"/admin/backend-keys/{key_id}", headers=ADMIN_HEADERS)
            await app.state.usage_writer.flush()

            audit_response = await client.get("/admin/audit-log", headers=ADMIN_HEADERS)

    entries = audit_response.json()
    matching = [e for e in entries if e["resource_id"] == key_id]
    actions = {e["action"] for e in matching}
    assert actions == {"backend_key.create", "backend_key.delete"}
    assert "sk-secret-value" not in json.dumps(entries)


@pytest.mark.asyncio
async def test_virtual_key_lifecycle_is_audited_without_leaking_the_token():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            created = await client.post(
                "/admin/virtual-keys", headers=ADMIN_HEADERS, json={"label": "cursor", "owner": "george"},
            )
            body = created.json()
            key_id, token = body["id"], body["key"]

            await client.patch(f"/admin/virtual-keys/{key_id}", headers=ADMIN_HEADERS, json={"label": "renamed"})
            await client.delete(f"/admin/virtual-keys/{key_id}", headers=ADMIN_HEADERS)
            await app.state.usage_writer.flush()

            audit_response = await client.get("/admin/audit-log", headers=ADMIN_HEADERS)

    entries = audit_response.json()
    matching = [e["action"] for e in entries if e["resource_id"] == key_id]
    assert matching.count("virtual_key.create") == 1
    assert matching.count("virtual_key.update") == 1
    assert matching.count("virtual_key.delete") == 1
    assert token not in json.dumps(entries)


@pytest.mark.asyncio
async def test_selection_strategy_update_is_audited():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            await client.put("/admin/selection-strategy", headers=ADMIN_HEADERS, json={"strategy": "round_robin"})
            await app.state.usage_writer.flush()

            audit_response = await client.get(
                "/admin/audit-log", headers=ADMIN_HEADERS, params={"action": "selection_strategy.update"}
            )

    entries = audit_response.json()
    assert len(entries) == 1
    assert entries[0]["resource_id"] == "round_robin"
    assert entries[0]["outcome"] == "success"


@pytest.mark.asyncio
async def test_chat_completion_with_no_backend_keys_is_audited_as_error():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            await _clear_non_ollama_backend_keys(client)

            created = await client.post("/admin/virtual-keys", headers=ADMIN_HEADERS, json={"label": "k"})
            token, vkey_id = created.json()["key"], created.json()["id"]

            response = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {token}"},
                json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
            )
            await app.state.usage_writer.flush()

            audit_response = await client.get(
                "/admin/audit-log", headers=ADMIN_HEADERS, params={"actor_id": vkey_id, "action": "chat.completion"}
            )

    assert response.status_code == 503
    entries = audit_response.json()
    assert len(entries) == 1
    assert entries[0]["outcome"] == "error"
    assert entries[0]["status_code"] == 503
    assert entries[0]["resource_id"] == "gpt-4o-mini"


@pytest.mark.asyncio
async def test_chat_completion_success_is_audited_with_backend_key_id():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            await _clear_non_ollama_backend_keys(client)

            backend_created = await client.post(
                "/admin/backend-keys", headers=ADMIN_HEADERS,
                json={"provider": "openai", "label": "acct-1", "api_key": "sk-x", "base_url": "http://upstream"},
            )
            backend_key_id = backend_created.json()["id"]

            vkey_created = await client.post("/admin/virtual-keys", headers=ADMIN_HEADERS, json={"label": "k"})
            token, vkey_id = vkey_created.json()["key"], vkey_created.json()["id"]

            def fake_upstream(_request: httpx.Request) -> httpx.Response:
                return httpx.Response(
                    200,
                    json={
                        "id": "chatcmpl-1", "object": "chat.completion", "choices": [],
                        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                    },
                )

            app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(fake_upstream))

            response = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {token}"},
                json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
            )
            await app.state.usage_writer.flush()

            audit_response = await client.get(
                "/admin/audit-log", headers=ADMIN_HEADERS, params={"actor_id": vkey_id, "action": "chat.completion"}
            )
            await app.state.http_client.aclose()

    assert response.status_code == 200
    entries = audit_response.json()
    assert len(entries) == 1
    assert entries[0]["outcome"] == "success"
    assert entries[0]["status_code"] == 200
    assert entries[0]["resource_id"] == "gpt-4o-mini"
    assert entries[0]["details"]["backend_key_id"] == backend_key_id


@pytest.mark.asyncio
async def test_audit_log_requires_admin_key():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            response = await client.get("/admin/audit-log")

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_audit_log_respects_limit_and_orders_newest_first():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            for i in range(3):
                await client.post("/admin/virtual-keys", headers=ADMIN_HEADERS, json={"label": f"k{i}"})
            await app.state.usage_writer.flush()

            response = await client.get("/admin/audit-log", headers=ADMIN_HEADERS, params={"limit": 2})

    entries = response.json()
    assert len(entries) == 2
    assert entries[0]["created_at"] >= entries[1]["created_at"]
