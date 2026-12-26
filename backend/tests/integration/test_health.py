import httpx
import pytest
from fastapi import FastAPI


@pytest.mark.anyio
async def test_liveness(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        response = await client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.anyio
async def test_openapi_documents_liveness(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        response = await client.get("/openapi.json")

    assert response.status_code == 200
    assert "/health/live" in response.json()["paths"]


@pytest.mark.anyio
async def test_openapi_documents_problem_response(
    app: FastAPI,
) -> None:
    document = app.openapi()

    schemas = document["components"]["schemas"]

    assert "ProblemDetail" in schemas
    assert "ValidationIssue" in schemas

    responses = document["paths"]["/health/live"]["get"]["responses"]

    assert (
        responses["500"]["content"]["application/problem+json"]["schema"]["$ref"]
        == "#/components/schemas/ProblemDetail"
    )

    assert "X-Request-ID" in responses["200"]["headers"]
    assert "X-Request-ID" in responses["500"]["headers"]
