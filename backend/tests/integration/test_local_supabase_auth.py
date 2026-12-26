import os
import secrets
from uuid import uuid4

import httpx
import jwt
import pytest

from semquill.api.deps import CurrentUser
from semquill.api.main import create_app
from semquill.config import Settings


@pytest.mark.anyio
@pytest.mark.skipif(
    os.getenv("SEMQUILL_LOCAL_AUTH_TEST") != "1",
    reason="Requires an explicitly enabled local Supabase stack",
)
async def test_real_local_supabase_authentication() -> None:
    settings = Settings()

    if (
        settings.app_env not in {"development", "test"}
        or str(settings.supabase_url).rstrip("/") != "http://127.0.0.1:54321"
    ):
        pytest.fail(
            "This test may only run against local Supabase",
            pytrace=False,
        )

    auth_url = str(settings.supabase_jwks_url).removesuffix("/.well-known/jwks.json")

    if auth_url not in {
        "http://127.0.0.1:54321/auth/v1",
        "http://host.docker.internal:54321/auth/v1",
    }:
        pytest.fail(
            "Unexpected local authentication endpoint",
            pytrace=False,
        )

    publishable_key = os.getenv("SEMQUILL_LOCAL_PUBLISHABLE_KEY", "")

    if not publishable_key.startswith("sb_publishable_"):
        pytest.fail(
            "A local Supabase publishable key is required",
            pytrace=False,
        )

    email = f"semquill-auth-smoke-{uuid4().hex}@example.com"
    password = secrets.token_urlsafe(24)

    async with httpx.AsyncClient(
        timeout=10,
        follow_redirects=False,
        trust_env=False,
    ) as auth_client:
        signup = await auth_client.post(
            f"{auth_url}/signup",
            headers={"apikey": publishable_key},
            json={
                "email": email,
                "password": password,
            },
        )

        if not signup.is_success:
            pytest.fail(
                f"Local signup failed: HTTP {signup.status_code}",
                pytrace=False,
            )

        signin = await auth_client.post(
            f"{auth_url}/token",
            params={"grant_type": "password"},
            headers={"apikey": publishable_key},
            json={
                "email": email,
                "password": password,
            },
        )

        if not signin.is_success:
            pytest.fail(
                f"Local sign-in failed: HTTP {signin.status_code}",
                pytrace=False,
            )

        session = signin.json()

    access_token = session.get("access_token")

    if not isinstance(access_token, str):
        pytest.fail(
            "Supabase did not issue an access token",
            pytrace=False,
        )

    expected_user_id = session["user"]["id"]

    assert jwt.get_unverified_header(access_token)["alg"] == "ES256"

    app = create_app(settings)

    @app.get("/test-protected")
    def protected(user: CurrentUser) -> dict[str, str]:
        return {"user_id": str(user.user_id)}

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.get(
                "/test-protected",
                headers={
                    "Authorization": f"Bearer {access_token}",
                },
            )

    assert response.status_code == 200
    assert response.json()["user_id"] == expected_user_id

    print(f"Verified synthetic local account: {email}")
