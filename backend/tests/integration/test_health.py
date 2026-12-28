import httpx
import pytest
from fastapi import FastAPI

from semquill.db.session import Database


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


@pytest.mark.parametrize(
    ("database_ready", "expected_status"),
    [
        (True, 200),
        (False, 503),
    ],
)
@pytest.mark.anyio
async def test_readiness(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    database_ready: bool,
    expected_status: int,
) -> None:
    async def fake_readiness(self: Database) -> bool:
        return database_ready

    monkeypatch.setattr(
        Database,
        "is_ready",
        fake_readiness,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        response = await client.get("/health/ready")

        assert response.status_code == expected_status

        if database_ready:
            assert response.json() == {"status": "ok"}
        else:
            assert response.headers["content-type"].startswith(
                "application/problem+json"
            )

            assert response.json()["code"] == "service_unavailable"
            assert response.json()["status"] == 503

        assert "X-Request-ID" in response.headers

        # Liveness must not depend on database availability.
        liveness_response = await client.get("/health/live")

        assert liveness_response.status_code == 200


@pytest.mark.anyio
async def test_database_lifecycle(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = False
    original_close = Database.close

    async def tracked_close(self: Database) -> None:
        nonlocal closed

        await original_close(self)
        closed = True

    monkeypatch.setattr(
        Database,
        "close",
        tracked_close,
    )

    async with app.router.lifespan_context(app):
        assert isinstance(app.state.database, Database)
        assert not closed

    assert closed
    assert not hasattr(app.state, "database")


def test_openapi_documents_readiness(
    app: FastAPI,
) -> None:
    document = app.openapi()

    operation = document["paths"]["/health/ready"]["get"]

    assert operation["operationId"] == "getReadiness"
    assert "security" not in operation

    responses = operation["responses"]

    assert "200" in responses
    assert "503" in responses

    assert (
        responses["503"]["content"]["application/problem+json"]["schema"]["$ref"]
        == "#/components/schemas/ProblemDetail"
    )

    assert "X-Request-ID" in responses["503"]["headers"]
