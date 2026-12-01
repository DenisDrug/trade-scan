import asyncio

import httpx

from app.main import app


def _preflight(origin: str) -> httpx.Response:
    async def run() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.options(
                "/analyze",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type",
                },
            )

    return asyncio.run(run())


def test_web_ui_origin_can_call_the_api() -> None:
    response = _preflight("http://localhost:8080")
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:8080"


def test_unknown_origin_is_not_allowed() -> None:
    response = _preflight("https://example.com")
    assert "access-control-allow-origin" not in response.headers
