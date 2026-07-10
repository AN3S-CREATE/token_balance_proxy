import httpx
import pytest

from tokenbalancer.main import create_app


@pytest.mark.asyncio
async def test_health_returns_ok():
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
