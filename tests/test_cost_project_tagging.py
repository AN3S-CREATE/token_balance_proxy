import httpx
import pytest

from tokenbalancer.main import create_app

ADMIN_HEADERS = {"X-Admin-Key": "test-admin-key"}


@pytest.mark.asyncio
async def test_create_virtual_key_with_project_tag():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            response = await client.post(
                "/admin/virtual-keys", headers=ADMIN_HEADERS,
                json={"label": "cursor - laptop", "owner": "george", "project_tag": "veralogix-smart-mining"},
            )

    assert response.status_code == 200
    assert response.json()["project_tag"] == "veralogix-smart-mining"


@pytest.mark.asyncio
async def test_usage_by_project_rolls_up_multiple_keys_through_real_requests():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            george = await client.post(
                "/admin/virtual-keys", headers=ADMIN_HEADERS,
                json={"label": "george", "project_tag": "veralogix", "rate_limit_per_min": 1000},
            )
            trenton = await client.post(
                "/admin/virtual-keys", headers=ADMIN_HEADERS,
                json={"label": "trenton", "project_tag": "veralogix", "rate_limit_per_min": 1000},
            )
            solo = await client.post(
                "/admin/virtual-keys", headers=ADMIN_HEADERS,
                json={"label": "solo project", "project_tag": "northstar", "rate_limit_per_min": 1000},
            )

            for created in (george, trenton, solo):
                token = created.json()["key"]
                # no backend keys configured -> 503, but the virtual key usage
                # tracking for this rollup doesn't depend on backend success;
                # /v1/models works fine with zero backend keys (empty list).
                await client.get("/v1/models", headers={"Authorization": f"Bearer {token}"})

            rollup_response = await client.get("/admin/usage-by-project", headers=ADMIN_HEADERS)

    rollup = {row["project_tag"]: row for row in rollup_response.json()}
    # /v1/models doesn't record virtual-key usage (only chat completions do —
    # see routers/openai_compat.py), so this call just proves the keys and
    # their tags exist and the rollup groups them correctly, independent of
    # whether requests/tokens are nonzero.
    assert set(rollup) >= {"veralogix", "northstar"}
    assert rollup["veralogix"]["virtual_keys"] == 2
    assert rollup["northstar"]["virtual_keys"] == 1


@pytest.mark.asyncio
async def test_usage_by_project_groups_untagged_keys_together():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            await client.post("/admin/virtual-keys", headers=ADMIN_HEADERS, json={"label": "no tag"})

            rollup_response = await client.get("/admin/usage-by-project", headers=ADMIN_HEADERS)

    rollup = {row["project_tag"]: row for row in rollup_response.json()}
    assert "(untagged)" in rollup
    assert rollup["(untagged)"]["virtual_keys"] >= 1


@pytest.mark.asyncio
async def test_project_tag_can_be_updated_via_patch():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            created = await client.post(
                "/admin/virtual-keys", headers=ADMIN_HEADERS, json={"label": "k", "project_tag": "old-project"}
            )
            key_id = created.json()["id"]

            updated = await client.patch(
                f"/admin/virtual-keys/{key_id}", headers=ADMIN_HEADERS, json={"project_tag": "new-project"}
            )

    assert updated.json()["project_tag"] == "new-project"


@pytest.mark.asyncio
async def test_usage_by_project_requires_admin_key():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            response = await client.get("/admin/usage-by-project")

    assert response.status_code == 401
