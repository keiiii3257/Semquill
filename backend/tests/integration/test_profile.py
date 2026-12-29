from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import NonCallableMagicMock, create_autospec
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI

from semquill.api.deps import get_profile_service
from semquill.application.profile_service import ProfileService
from semquill.application.profile_types import (
    ProfileData,
    ProfilePreferences,
    ProfileUpdate,
)


@pytest.fixture
def profile_data(user_id: UUID) -> ProfileData:
    timestamp = datetime(
        2026,
        12,
        28,
        18,
        0,
        tzinfo=UTC,
    )

    return ProfileData(
        id=user_id,
        display_name=None,
        timezone="UTC",
        preferences=ProfilePreferences(
            default_missing_policy="zero",
        ),
        ai_consent_at=None,
        created_at=timestamp,
        updated_at=timestamp,
    )


@pytest.fixture
def mock_profile_service(
    auth_app: FastAPI,
    profile_data: ProfileData,
) -> NonCallableMagicMock:
    service: NonCallableMagicMock = create_autospec(
        ProfileService,
        instance=True,
        spec_set=True,
    )

    service.get_profile.return_value = profile_data
    service.patch_profile.return_value = profile_data

    def override_profile_service() -> NonCallableMagicMock:
        return service

    auth_app.dependency_overrides[get_profile_service] = override_profile_service

    return service


@pytest.mark.anyio
@pytest.mark.parametrize(
    "method",
    ["GET", "PATCH"],
)
async def test_profile_endpoints_require_authentication(
    app: FastAPI,
    method: str,
) -> None:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        response = await client.request(
            method,
            "/api/v1/me",
            json={} if method == "PATCH" else None,
        )

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"

    assert response.headers["content-type"].startswith("application/problem+json")

    body = response.json()

    assert body["status"] == 401
    assert body["code"] == "unauthorized"
    assert body["request_id"] == response.headers["X-Request-ID"]


def test_openapi_documents_profile_endpoints(
    app: FastAPI,
) -> None:
    document = app.openapi()

    path = document["paths"]["/api/v1/me"]

    assert path["get"]["operationId"] == "getMe"
    assert path["patch"]["operationId"] == "patchMe"

    for method in ("get", "patch"):
        operation = path[method]

        assert {"SupabaseBearer": []} in operation["security"]

        responses = operation["responses"]

        assert "200" in responses
        assert "401" in responses
        assert "503" in responses
        assert "500" in responses

        assert "Cache-Control" in responses["200"]["headers"]

        assert "WWW-Authenticate" in responses["401"]["headers"]

        assert "application/problem+json" in responses["401"]["content"]

        response_schema = responses["200"]["content"]["application/json"]["schema"]

        assert response_schema["$ref"] == ("#/components/schemas/ProfileResponse")

    assert "400" in path["patch"]["responses"]
    assert "422" in path["patch"]["responses"]

    assert "application/problem+json" in path["patch"]["responses"]["422"]["content"]


@pytest.mark.anyio
async def test_get_me_authenticated(
    client: httpx.AsyncClient,
    access_token: str,
    user_id: UUID,
    mock_profile_service: NonCallableMagicMock,
) -> None:
    response = await client.get(
        "/api/v1/me",
        headers={
            "Authorization": f"Bearer {access_token}",
            "X-Request-ID": "profile-get-test",
        },
    )

    assert response.status_code == 200

    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Request-ID"] == "profile-get-test"

    assert response.json() == {
        "id": str(user_id),
        "display_name": None,
        "timezone": "UTC",
        "preferences": {
            "default_missing_policy": "zero",
        },
        "ai_consent_at": None,
        "created_at": "2026-12-28T18:00:00Z",
        "updated_at": "2026-12-28T18:00:00Z",
    }

    mock_profile_service.get_profile.assert_awaited_once_with(
        user_id,
    )

    mock_profile_service.patch_profile.assert_not_awaited()


@pytest.mark.anyio
async def test_patch_me_authenticated(
    client: httpx.AsyncClient,
    access_token: str,
    user_id: UUID,
    profile_data: ProfileData,
    mock_profile_service: NonCallableMagicMock,
) -> None:
    updated_profile = replace(
        profile_data,
        display_name="Ngoc",
        timezone="America/Chicago",
        preferences=ProfilePreferences(
            default_missing_policy="exclude",
        ),
    )

    mock_profile_service.patch_profile.return_value = updated_profile

    response = await client.patch(
        "/api/v1/me",
        headers={
            "Authorization": f"Bearer {access_token}",
        },
        json={
            "display_name": "  Ngoc  ",
            "timezone": "America/Chicago",
            "preferences": {
                "default_missing_policy": "exclude",
            },
        },
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"

    body = response.json()

    assert body["id"] == str(user_id)
    assert body["display_name"] == "Ngoc"
    assert body["timezone"] == "America/Chicago"
    assert body["preferences"] == {
        "default_missing_policy": "exclude",
    }

    mock_profile_service.patch_profile.assert_awaited_once_with(
        user_id,
        {
            "display_name": "Ngoc",
            "timezone": "America/Chicago",
            "preferences": {
                "default_missing_policy": "exclude",
            },
        },
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({}, {}),
        (
            {"display_name": None},
            {"display_name": None},
        ),
        (
            {"timezone": "America/Chicago"},
            {"timezone": "America/Chicago"},
        ),
        (
            {"preferences": {}},
            {"preferences": {}},
        ),
        (
            {
                "preferences": {
                    "default_missing_policy": "zero",
                },
            },
            {
                "preferences": {
                    "default_missing_policy": "zero",
                },
            },
        ),
    ],
)
async def test_patch_me_partial_updates(
    client: httpx.AsyncClient,
    access_token: str,
    user_id: UUID,
    mock_profile_service: NonCallableMagicMock,
    payload: dict[str, object],
    expected: ProfileUpdate,
) -> None:
    response = await client.patch(
        "/api/v1/me",
        headers={
            "Authorization": f"Bearer {access_token}",
        },
        json=payload,
    )

    assert response.status_code == 200

    mock_profile_service.patch_profile.assert_awaited_once_with(
        user_id,
        expected,
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("payload", "pointer"),
    [
        (
            {"display_name": ""},
            "/display_name",
        ),
        (
            {"timezone": "Invalid/Timezone"},
            "/timezone",
        ),
        (
            {"timezone": None},
            "/timezone",
        ),
        (
            {"preferences": None},
            "/preferences",
        ),
        (
            {
                "preferences": {
                    "default_missing_policy": "invalid",
                },
            },
            "/preferences/default_missing_policy",
        ),
        (
            {
                "id": "550e8400-e29b-41d4-a716-446655440000",
            },
            "/id",
        ),
        (
            {"ai_consent_at": None},
            "/ai_consent_at",
        ),
        (
            {
                "preferences": {
                    "max_session_min": 90,
                },
            },
            "/preferences/max_session_min",
        ),
    ],
)
async def test_patch_me_validation_errors(
    client: httpx.AsyncClient,
    access_token: str,
    mock_profile_service: NonCallableMagicMock,
    payload: dict[str, object],
    pointer: str,
) -> None:
    response = await client.patch(
        "/api/v1/me",
        headers={
            "Authorization": f"Bearer {access_token}",
        },
        json=payload,
    )

    assert response.status_code == 422

    assert response.headers["content-type"].startswith("application/problem+json")

    body = response.json()

    assert body["code"] == "validation_error"
    assert body["status"] == 422

    assert body["request_id"] == response.headers["X-Request-ID"]

    assert any(issue["pointer"] == pointer for issue in body["errors"])

    mock_profile_service.patch_profile.assert_not_awaited()


@pytest.mark.anyio
async def test_patch_me_malformed_json(
    client: httpx.AsyncClient,
    access_token: str,
    mock_profile_service: NonCallableMagicMock,
) -> None:
    response = await client.patch(
        "/api/v1/me",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        content='{"timezone":',
    )

    assert response.status_code == 400
    assert response.json()["code"] == "malformed_request"

    mock_profile_service.patch_profile.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "method",
    ["GET", "PATCH"],
)
async def test_profile_rejects_invalid_token(
    client: httpx.AsyncClient,
    mock_profile_service: NonCallableMagicMock,
    method: str,
) -> None:
    response = await client.request(
        method,
        "/api/v1/me",
        headers={
            "Authorization": "Bearer invalid-token",
        },
        json={} if method == "PATCH" else None,
    )

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["code"] == "unauthorized"

    mock_profile_service.get_profile.assert_not_awaited()
    mock_profile_service.patch_profile.assert_not_awaited()


@pytest.mark.anyio
async def test_profile_authentication_unavailable(
    client: httpx.AsyncClient,
    access_token: str,
    jwks_status: list[int],
    mock_profile_service: NonCallableMagicMock,
) -> None:
    jwks_status[0] = 503

    response = await client.get(
        "/api/v1/me",
        headers={
            "Authorization": f"Bearer {access_token}",
        },
    )

    assert response.status_code == 503
    assert response.json()["code"] == "service_unavailable"
    assert "Retry-After" in response.headers

    mock_profile_service.get_profile.assert_not_awaited()


@pytest.mark.anyio
async def test_profile_internal_error(
    client: httpx.AsyncClient,
    access_token: str,
    mock_profile_service: NonCallableMagicMock,
) -> None:
    mock_profile_service.get_profile.side_effect = RuntimeError(
        "internal-test-error-marker"
    )

    response = await client.get(
        "/api/v1/me",
        headers={
            "Authorization": f"Bearer {access_token}",
        },
    )

    assert response.status_code == 500

    body = response.json()

    assert body["status"] == 500
    assert body["code"] == "internal_error"

    assert body["request_id"] == response.headers["X-Request-ID"]

    assert "internal-test-error-marker" not in response.text
