import httpx
import pytest

from tokenbalancer.main import create_app

ADMIN_HEADERS = {"X-Admin-Key": "test-admin-key"}


@pytest.mark.asyncio
async def test_missing_bearer_token_is_openai_shaped_401():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            response = await client.get("/v1/models")

    assert response.status_code == 401
    body = response.json()
    assert body["error"]["type"] == "authentication_error"


@pytest.mark.asyncio
async def test_invalid_virtual_key_returns_401():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            response = await client.get("/v1/models", headers={"Authorization": "Bearer tb-not-real"})

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_valid_virtual_key_is_accepted():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            created = await client.post(
                "/admin/virtual-keys",
                headers=ADMIN_HEADERS,
                json={"label": "test client", "rate_limit_per_min": 60},
            )
            token = created.json()["key"]

            response = await client.get("/v1/models", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200


@pytest.mark.asyncio
async def test_exceeding_rate_limit_returns_429_and_other_keys_unaffected():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            limited = await client.post(
                "/admin/virtual-keys",
                headers=ADMIN_HEADERS,
                json={"label": "limited client", "rate_limit_per_min": 1},
            )
            limited_token = limited.json()["key"]

            unlimited = await client.post(
                "/admin/virtual-keys",
                headers=ADMIN_HEADERS,
                json={"label": "other client", "rate_limit_per_min": 60},
            )
            unlimited_token = unlimited.json()["key"]

            first = await client.get("/v1/models", headers={"Authorization": f"Bearer {limited_token}"})
            second = await client.get("/v1/models", headers={"Authorization": f"Bearer {limited_token}"})
            other = await client.get("/v1/models", headers={"Authorization": f"Bearer {unlimited_token}"})

    assert first.status_code == 200
    assert second.status_code == 429
    assert second.json()["error"]["type"] == "rate_limit_error"
    assert second.json()["error"]["retry_after"] >= 1
    assert other.status_code == 200


@pytest.mark.asyncio
async def test_revoked_key_is_rejected():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            created = await client.post(
                "/admin/virtual-keys", headers=ADMIN_HEADERS, json={"label": "throwaway"}
            )
            body = created.json()
            token, key_id = body["key"], body["id"]

            await client.delete(f"/admin/virtual-keys/{key_id}", headers=ADMIN_HEADERS)
            response = await client.get("/v1/models", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
