from datetime import UTC, datetime
from uuid import UUID

import pytest
from pydantic import ValidationError

from semquill.api.schemas.profile import (
    ProfilePatch,
    ProfileResponse,
)
from semquill.application.profile_types import (
    ProfileData,
    ProfilePreferences,
)


def test_empty_patch() -> None:
    patch = ProfilePatch()

    assert patch.model_dump(exclude_unset=True) == {}


def test_valid_profile_patch() -> None:
    patch = ProfilePatch.model_validate(
        {
            "display_name": "  Ngọc  ",
            "timezone": "America/Chicago",
            "preferences": {
                "default_missing_policy": "exclude",
            },
        },
    )

    assert patch.model_dump(exclude_unset=True) == {
        "display_name": "Ngọc",
        "timezone": "America/Chicago",
        "preferences": {
            "default_missing_policy": "exclude",
        },
    }


def test_omitted_fields_are_not_included() -> None:
    patch = ProfilePatch(
        timezone="Asia/Ho_Chi_Minh",
    )

    assert patch.model_dump(exclude_unset=True) == {
        "timezone": "Asia/Ho_Chi_Minh",
    }


def test_explicit_null_clears_display_name() -> None:
    patch = ProfilePatch(
        display_name=None,
    )

    assert patch.model_dump(exclude_unset=True) == {
        "display_name": None,
    }


def test_empty_preferences_patch() -> None:
    patch = ProfilePatch.model_validate(
        {"preferences": {}},
    )

    assert patch.model_dump(exclude_unset=True) == {
        "preferences": {},
    }


def test_explicit_default_policy() -> None:
    patch = ProfilePatch.model_validate(
        {
            "preferences": {
                "default_missing_policy": "zero",
            },
        },
    )

    assert patch.model_dump(exclude_unset=True) == {
        "preferences": {
            "default_missing_policy": "zero",
        },
    }


@pytest.mark.parametrize(
    "timezone",
    [
        "UTC",
        "America/Chicago",
        "America/New_York",
        "Asia/Ho_Chi_Minh",
        "Europe/London",
    ],
)
def test_valid_timezones(timezone: str) -> None:
    patch = ProfilePatch(timezone=timezone)

    assert patch.timezone == timezone


@pytest.mark.parametrize(
    "payload",
    [
        {"display_name": ""},
        {"display_name": "   "},
        {"display_name": "a" * 101},
        {"display_name": 123},
        {"display_name": "Ngoc\x00Quach"},
        {"display_name": "Ngoc\nQuach"},
        {"timezone": ""},
        {"timezone": None},
        {"timezone": "Central Time"},
        {"timezone": "Not/A_Timezone"},
        {"timezone": "../../etc/passwd"},
        {"timezone": 123},
        {"preferences": None},
        {"preferences": []},
        {"preferences": {"default_missing_policy": None}},
        {"preferences": {"default_missing_policy": "invalid"}},
        {"preferences": {"default_missing_policy": True}},
        {"preferences": {"unknown": 123}},
        {"preferences": {"max_session_min": 90}},
        {"id": "another-user"},
        {"user_id": "another-user"},
        {"ai_consent_at": None},
        {"created_at": "2026-12-28T02:00:00Z"},
        {"updated_at": "2026-12-28T02:00:00Z"},
        {"unknown": "value"},
    ],
)
def test_invalid_profile_patch(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        ProfilePatch.model_validate(payload)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({}, {}),
        (
            {"display_name": None},
            {"display_name": None},
        ),
        (
            {"display_name": "  Ngọc  "},
            {"display_name": "Ngọc"},
        ),
        (
            {"timezone": "UTC"},
            {"timezone": "UTC"},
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
        (
            {
                "display_name": "Ngoc",
                "timezone": "America/Chicago",
                "preferences": {
                    "default_missing_policy": "exclude",
                },
            },
            {
                "display_name": "Ngoc",
                "timezone": "America/Chicago",
                "preferences": {
                    "default_missing_policy": "exclude",
                },
            },
        ),
    ],
)
def test_profile_patch_to_update(
    payload: dict[str, object],
    expected: dict[str, object],
) -> None:
    patch = ProfilePatch.model_validate(payload)

    assert patch.to_update() == expected


def test_profile_response_from_application_data() -> None:
    timestamp = datetime(
        2026,
        12,
        28,
        18,
        0,
        tzinfo=UTC,
    )

    profile = ProfileData(
        id=UUID("550e8400-e29b-41d4-a716-446655440000"),
        display_name="Ngoc",
        timezone="America/Chicago",
        preferences=ProfilePreferences(
            default_missing_policy="exclude",
        ),
        ai_consent_at=None,
        created_at=timestamp,
        updated_at=timestamp,
    )

    response = ProfileResponse.model_validate(
        profile,
        from_attributes=True,
    )

    assert response.model_dump(mode="json") == {
        "id": "550e8400-e29b-41d4-a716-446655440000",
        "display_name": "Ngoc",
        "timezone": "America/Chicago",
        "preferences": {
            "default_missing_policy": "exclude",
        },
        "ai_consent_at": None,
        "created_at": "2026-12-28T18:00:00Z",
        "updated_at": "2026-12-28T18:00:00Z",
    }
