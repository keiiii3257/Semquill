from uuid import UUID

import httpx
import pytest


@pytest.mark.anyio
async def test_authenticated_request(
    client: httpx.AsyncClient,
    access_token: str,
    user_id: UUID,
) -> None:
    response = await client.get(
        "/test-protected",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == 200
    assert response.json()["user_id"] == str(user_id)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "headers",
    [
        [],
        [("Authorization", "Basic credentials")],
        [("Authorization", "Bearer")],
        [("Authorization", "Bearer invalid-token")],
    ],
)
async def test_unauthenticated_request(
    client: httpx.AsyncClient,
    headers: list[tuple[str, str]],
) -> None:
    response = await client.get(
        "/test-protected",
        headers=headers,
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json()["code"] == "unauthorized"


@pytest.mark.anyio
async def test_duplicate_authorization_headers(
    client: httpx.AsyncClient,
    access_token: str,
    jwks_requests: list[str],
) -> None:
    response = await client.get(
        "/test-protected",
        headers=[
            ("Authorization", f"Bearer {access_token}"),
            ("Authorization", f"Bearer {access_token}"),
        ],
    )

    assert response.status_code == 401
    assert jwks_requests == []


@pytest.mark.anyio
async def test_query_parameter_token_rejected(
    client: httpx.AsyncClient,
    access_token: str,
) -> None:
    response = await client.get(
        "/test-protected",
        params={"access_token": access_token},
    )

    assert response.status_code == 401


@pytest.mark.anyio
async def test_jwks_unavailable_response(
    client: httpx.AsyncClient,
    access_token: str,
    jwks_status: list[int],
) -> None:
    jwks_status[0] = 503

    response = await client.get(
        "/test-protected",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == 503
    assert response.json()["code"] == "service_unavailable"
    assert "retry-after" in response.headers
    assert "X-Request-ID" in response.headers


@pytest.mark.anyio
async def test_health_remains_public(
    client: httpx.AsyncClient,
    jwks_requests: list[str],
) -> None:
    response = await client.get("/health/live")

    assert response.status_code == 200
    assert jwks_requests == []


@pytest.mark.anyio
async def test_authentication_openapi(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/openapi.json")

    document = response.json()

    security = document["components"]["securitySchemes"]

    assert security["SupabaseBearer"]["scheme"] == "bearer"

    protected = document["paths"]["/test-protected"]["get"]

    assert {"SupabaseBearer": []} in protected["security"]

    responses = protected["responses"]

    for status in ("401", "503"):
        assert (
            responses[status]["content"]["application/problem+json"]["schema"]["$ref"]
            == "#/components/schemas/ProblemDetail"
        )

    assert "WWW-Authenticate" in responses["401"]["headers"]
    assert "Retry-After" in responses["503"]["headers"]

    health = document["paths"]["/health/live"]["get"]

    assert "security" not in health
