import httpx
import pytest

from tokenbalancer.main import create_app


@pytest.mark.asyncio
async def test_admin_endpoints_require_correct_key():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            no_key = await client.get("/admin/backend-keys")
            wrong_key = await client.get("/admin/backend-keys", headers={"X-Admin-Key": "wrong"})
            correct_key = await client.get("/admin/backend-keys", headers={"X-Admin-Key": "test-admin-key"})

    assert no_key.status_code == 401
    assert wrong_key.status_code == 401
    assert correct_key.status_code == 200


@pytest.mark.asyncio
async def test_create_backend_key_never_returns_api_key():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            response = await client.post(
                "/admin/backend-keys",
                headers={"X-Admin-Key": "test-admin-key"},
                json={"provider": "openai", "label": "test key", "api_key": "sk-secret", "base_url": "http://x"},
            )

    assert response.status_code == 200
    assert "sk-secret" not in response.text
