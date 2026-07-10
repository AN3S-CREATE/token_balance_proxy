import httpx
import pytest

from tokenbalancer.main import create_app

ADMIN_HEADERS = {"X-Admin-Key": "test-admin-key"}


@pytest.mark.asyncio
async def test_selection_strategy_get_and_put_take_effect_without_restart():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            initial = await client.get("/admin/selection-strategy", headers=ADMIN_HEADERS)
            assert initial.json() == {"strategy": "least_loaded"}

            updated = await client.put(
                "/admin/selection-strategy", headers=ADMIN_HEADERS, json={"strategy": "round_robin"}
            )
            assert updated.status_code == 200
            assert updated.json() == {"strategy": "round_robin"}

            # the change is visible on the very next GET — same process, no restart
            confirm = await client.get("/admin/selection-strategy", headers=ADMIN_HEADERS)
            assert confirm.json() == {"strategy": "round_robin"}

            # the actual KeySelector instance in app.state was mutated, not just the config
            assert app.state.key_selector.strategy_name == "round_robin"


@pytest.mark.asyncio
async def test_selection_strategy_rejects_unknown_name():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            response = await client.put(
                "/admin/selection-strategy", headers=ADMIN_HEADERS, json={"strategy": "not-a-strategy"}
            )

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_virtual_key_update_changes_rate_limit_without_new_token():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            created = await client.post(
                "/admin/virtual-keys", headers=ADMIN_HEADERS,
                json={"label": "before update", "rate_limit_per_min": 5},
            )
            body = created.json()
            key_id, token = body["id"], body["key"]

            updated = await client.patch(
                f"/admin/virtual-keys/{key_id}", headers=ADMIN_HEADERS,
                json={"rate_limit_per_min": 500, "label": "after update"},
            )

            assert updated.status_code == 200
            assert updated.json()["rate_limit_per_min"] == 500
            assert updated.json()["label"] == "after update"

            # the original token still authenticates — it was never regenerated
            models_response = await client.get("/v1/models", headers={"Authorization": f"Bearer {token}"})
            assert models_response.status_code == 200


@pytest.mark.asyncio
async def test_virtual_key_disable_is_a_reversible_soft_revoke():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            created = await client.post(
                "/admin/virtual-keys", headers=ADMIN_HEADERS, json={"label": "soft revoke test"}
            )
            body = created.json()
            key_id, token = body["id"], body["key"]

            await client.patch(f"/admin/virtual-keys/{key_id}", headers=ADMIN_HEADERS, json={"enabled": False})
            disabled_response = await client.get("/v1/models", headers={"Authorization": f"Bearer {token}"})
            assert disabled_response.status_code == 401

            await client.patch(f"/admin/virtual-keys/{key_id}", headers=ADMIN_HEADERS, json={"enabled": True})
            reenabled_response = await client.get("/v1/models", headers={"Authorization": f"Bearer {token}"})
            assert reenabled_response.status_code == 200


@pytest.mark.asyncio
async def test_virtual_key_patch_distinguishes_omitted_from_explicit_null():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            created = await client.post(
                "/admin/virtual-keys", headers=ADMIN_HEADERS,
                json={"label": "k", "owner": "alice"},
            )
            key_id = created.json()["id"]

            # omitting "owner" from the body must leave it untouched
            after_unrelated_update = await client.patch(
                f"/admin/virtual-keys/{key_id}", headers=ADMIN_HEADERS, json={"label": "renamed"}
            )
            assert after_unrelated_update.json()["owner"] == "alice"

            # sending "owner": null must actually clear it
            after_explicit_null = await client.patch(
                f"/admin/virtual-keys/{key_id}", headers=ADMIN_HEADERS, json={"owner": None}
            )
            assert after_explicit_null.json()["owner"] is None


@pytest.mark.asyncio
async def test_virtual_key_update_returns_404_for_unknown_id():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            response = await client.patch(
                "/admin/virtual-keys/does-not-exist", headers=ADMIN_HEADERS, json={"label": "x"}
            )

    assert response.status_code == 404
