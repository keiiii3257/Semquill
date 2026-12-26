from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel


class ExamplePayload(BaseModel):
    count: int


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    @app.post("/test-payload")
    def validate_payload(payload: ExamplePayload) -> dict[str, int]:
        return {"count": payload.count}

    @app.get("/test-unauthorized")
    def unauthorized() -> None:
        raise HTTPException(
            status_code=401,
            detail="Sensitive internal information",
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.get("/test-internal-error")
    def internal_error() -> None:
        raise RuntimeError("Sensitive database connection information")

    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as test_client:
        yield test_client


@pytest.mark.anyio
async def test_not_found_problem(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get(
        "/nonexistent",
        headers={"X-Request-ID": "test-404"},
    )

    body = response.json()

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert body["type"] == "/problems/not_found"
    assert body["code"] == "not_found"
    assert body["status"] == 404
    assert body["request_id"] == "test-404"
    assert "errors" not in body


@pytest.mark.anyio
async def test_method_not_allowed_problem(
    client: httpx.AsyncClient,
) -> None:
    response = await client.post("/health/live")

    assert response.status_code == 405
    assert response.json()["code"] == "method_not_allowed"
    assert "GET" in response.headers["allow"]


@pytest.mark.anyio
async def test_validation_problem(
    client: httpx.AsyncClient,
) -> None:
    response = await client.post(
        "/test-payload",
        json={"count": "private-input"},
    )

    body = response.json()

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert body["code"] == "validation_error"
    assert body["errors"][0]["pointer"] == "/count"
    assert body["request_id"] == response.headers["X-Request-ID"]
    assert "private-input" not in response.text


@pytest.mark.anyio
async def test_malformed_json_problem(
    client: httpx.AsyncClient,
) -> None:
    response = await client.post(
        "/test-payload",
        content='{"count":',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400
    assert response.json()["code"] == "malformed_request"


@pytest.mark.anyio
async def test_unauthorized_problem(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/test-unauthorized")

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert response.headers["www-authenticate"] == "Bearer"
    assert "Sensitive internal information" not in response.text


@pytest.mark.anyio
async def test_internal_error_problem(
    client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    response = await client.get(
        "/test-internal-error",
        headers={"X-Request-ID": "test-500"},
    )

    body = response.json()

    assert response.status_code == 500
    assert response.headers["content-type"] == "application/problem+json"

    assert body["type"] == "/problems/internal_error"
    assert body["code"] == "internal_error"
    assert body["status"] == 500
    assert body["request_id"] == "test-500"

    assert response.headers["X-Request-ID"] == "test-500"

    assert "Sensitive database connection information" not in response.text
    assert "Sensitive database connection information" not in caplog.text
    assert "test-500" in caplog.text


@pytest.mark.anyio
async def test_internal_error_preserves_cors(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get(
        "/test-internal-error",
        headers={"Origin": "http://localhost:5173"},
    )

    assert response.status_code == 500
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "X-Request-ID" in response.headers


@pytest.mark.anyio
async def test_openapi_documents_validation_problem(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/openapi.json")

    assert response.status_code == 200

    document = response.json()

    responses = document["paths"]["/test-payload"]["post"]["responses"]

    for status in ("400", "422"):
        schema = responses[status]["content"]["application/problem+json"]["schema"]

        assert schema["$ref"] == "#/components/schemas/ProblemDetail"
