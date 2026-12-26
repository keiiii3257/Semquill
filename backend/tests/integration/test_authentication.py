from collections.abc import AsyncIterator
from time import time
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from jwt.algorithms import ECAlgorithm

from semquill.api.deps import CurrentUser
from semquill.api.main import create_app
from semquill.config import Settings

KEY_ID = "integration-test-key"


@pytest.fixture
def signing_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture
def user_id() -> UUID:
    return uuid4()


@pytest.fixture
def access_token(
    signing_key: ec.EllipticCurvePrivateKey,
    user_id: UUID,
    settings: Settings,
) -> str:
    return jwt.encode(
        {
            "iss": str(settings.supabase_jwt_issuer),
            "aud": settings.supabase_jwt_audience,
            "sub": str(user_id),
            "role": "authenticated",
            "exp": int(time()) + 600,
        },
        signing_key,
        algorithm="ES256",
        headers={"kid": KEY_ID},
    )


@pytest.fixture
def jwks_requests() -> list[str]:
    return []


@pytest.fixture
def jwks_status() -> list[int]:
    return [200]


@pytest.fixture
def auth_app(
    settings: Settings,
    signing_key: ec.EllipticCurvePrivateKey,
    jwks_requests: list[str],
    jwks_status: list[int],
) -> FastAPI:
    jwk = ECAlgorithm.to_jwk(
        signing_key.public_key(),
        as_dict=True,
    )

    jwk.update(
        {
            "kid": KEY_ID,
            "alg": "ES256",
            "use": "sig",
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        jwks_requests.append(str(request.url))

        return httpx.Response(
            jwks_status[0],
            json={"keys": [jwk]},
        )

    app = create_app(
        settings,
        jwks_transport=httpx.MockTransport(handler),
    )

    @app.get("/test-protected")
    def protected(user: CurrentUser) -> dict[str, str]:
        return {"user_id": str(user.user_id)}

    return app


@pytest.fixture
async def client(
    auth_app: FastAPI,
) -> AsyncIterator[httpx.AsyncClient]:
    async with auth_app.router.lifespan_context(auth_app):
        transport = httpx.ASGITransport(app=auth_app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as test_client:
            yield test_client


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
