"""Tests for health probe endpoints and request ID propagation."""

from collections.abc import AsyncGenerator

from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import OperationalError

from src.core.database import get_db
from src.main import create_app


async def test_health_live(client: AsyncClient) -> None:
    response = await client.get("/health/live", headers={"X-Request-ID": "req-live-1"})

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "req-live-1"
    assert response.json() == {
        "status": "ok",
        "service": "ugly-fruit-be",
        "version": "0.1.0",
    }


async def test_health_ready_connected(client: AsyncClient) -> None:
    response = await client.get("/health/ready")

    assert response.status_code == 200
    assert "X-Request-ID" in response.headers
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"
    assert isinstance(body["latency_ms"], int | float)


async def test_health_ready_disconnected_returns_503() -> None:
    app = create_app()

    class BrokenSession:
        async def execute(self, _statement: object) -> None:
            raise OperationalError("SELECT 1", {}, Exception("db down"))

    async def _broken_get_db() -> AsyncGenerator[BrokenSession, None]:
        yield BrokenSession()

    app.dependency_overrides[get_db] = _broken_get_db
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as async_client:
        response = await async_client.get("/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["database"] == "disconnected"
