from collections.abc import AsyncIterator
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI, Request


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as test_client:
        yield test_client


@pytest.mark.anyio
@pytest.mark.parametrize(
    "headers",
    [
        [],
        [("X-Request-ID", "")],
        [("X-Request-ID", "invalid id")],
        [("X-Request-ID", "a" * 129)],
        [
            ("X-Request-ID", "first"),
            ("X-Request-ID", "second"),
        ],
    ],
)
async def test_generates_request_id(
    client: httpx.AsyncClient,
    headers: list[tuple[str, str]],
) -> None:
    response = await client.get("/health/live", headers=headers)

    assert response.status_code == 200
    assert UUID(response.headers["X-Request-ID"]).version == 4


@pytest.mark.anyio
async def test_preserves_valid_request_id(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get(
        "/health/live",
        headers={"X-Request-ID": "test-request-123"},
    )

    assert response.headers["X-Request-ID"] == "test-request-123"


@pytest.mark.anyio
async def test_requests_receive_distinct_ids(
    client: httpx.AsyncClient,
) -> None:
    first = await client.get("/health/live")
    second = await client.get("/health/live")

    assert first.headers["X-Request-ID"] != second.headers["X-Request-ID"]


@pytest.mark.anyio
async def test_request_id_available_in_state(
    app: FastAPI,
    client: httpx.AsyncClient,
) -> None:
    @app.get("/test-request-id")
    def get_request_id(request: Request) -> dict[str, str]:
        return {"request_id": str(request.state.request_id)}

    response = await client.get("/test-request-id")

    assert response.json()["request_id"] == response.headers["X-Request-ID"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("origin", "expected_status"),
    [
        ("http://localhost:5173", 200),
        ("https://unknown.example.com", 400),
    ],
)
async def test_request_id_on_preflight(
    client: httpx.AsyncClient,
    origin: str,
    expected_status: int,
) -> None:
    response = await client.options(
        "/health/live",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
        },
    )

    assert response.status_code == expected_status
    assert "X-Request-ID" in response.headers


@pytest.mark.anyio
async def test_request_id_on_not_found(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/nonexistent")

    assert response.status_code == 404
    assert "X-Request-ID" in response.headers
