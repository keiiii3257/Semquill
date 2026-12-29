from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest

from semquill.application.profile_service import (
    build_profile_changes,
    to_profile_data,
)
from semquill.application.profile_types import (
    MissingPolicy,
    ProfileUpdate,
)
from semquill.db.models import Profile
from semquill.db.queries.profiles import ProfileChanges


@pytest.fixture
def profile() -> Profile:
    timestamp = datetime(
        2026,
        12,
        28,
        12,
        0,
        tzinfo=timezone(timedelta(hours=-6)),
    )

    return Profile(
        id=UUID("550e8400-e29b-41d4-a716-446655440000"),
        display_name="Student",
        timezone="America/Chicago",
        preferences={
            "default_missing_policy": "zero",
            "max_session_min": 90,
            "daily_study_cap_min": 240,
        },
        ai_consent_at=None,
        created_at=timestamp,
        updated_at=timestamp,
    )


@pytest.mark.parametrize(
    ("patch", "expected"),
    [
        ({}, {}),
        (
            {"display_name": "Ngoc"},
            {"display_name": "Ngoc"},
        ),
        (
            {"display_name": None},
            {"display_name": None},
        ),
        (
            {"timezone": "Asia/Ho_Chi_Minh"},
            {"timezone": "Asia/Ho_Chi_Minh"},
        ),
        (
            {"preferences": {}},
            {},
        ),
        (
            {
                "preferences": {
                    "default_missing_policy": "zero",
                },
            },
            {},
        ),
        (
            {
                "preferences": {
                    "default_missing_policy": "exclude",
                },
            },
            {
                "preferences": {
                    "default_missing_policy": "exclude",
                    "max_session_min": 90,
                    "daily_study_cap_min": 240,
                },
            },
        ),
        (
            {
                "display_name": "Student",
                "timezone": "America/Chicago",
                "preferences": {
                    "default_missing_policy": "zero",
                },
            },
            {},
        ),
        (
            {
                "display_name": "Ngoc",
                "timezone": "Asia/Ho_Chi_Minh",
                "preferences": {
                    "default_missing_policy": "exclude",
                },
            },
            {
                "display_name": "Ngoc",
                "timezone": "Asia/Ho_Chi_Minh",
                "preferences": {
                    "default_missing_policy": "exclude",
                    "max_session_min": 90,
                    "daily_study_cap_min": 240,
                },
            },
        ),
    ],
)
def test_build_profile_changes(
    profile: Profile,
    patch: ProfileUpdate,
    expected: ProfileChanges,
) -> None:
    changes = build_profile_changes(
        profile,
        patch,
    )

    assert changes == expected

    # Building changes must not mutate the original object.
    assert profile.display_name == "Student"
    assert profile.timezone == "America/Chicago"
    assert profile.preferences == {
        "default_missing_policy": "zero",
        "max_session_min": 90,
        "daily_study_cap_min": 240,
    }


@pytest.mark.parametrize(
    ("policy", "has_consent"),
    [
        ("zero", False),
        ("exclude", True),
    ],
)
def test_to_profile_data(
    profile: Profile,
    policy: MissingPolicy,
    has_consent: bool,
) -> None:
    profile.preferences["default_missing_policy"] = policy

    if has_consent:
        profile.ai_consent_at = profile.created_at

    result = to_profile_data(profile)

    expected_timestamp = datetime(
        2026,
        12,
        28,
        18,
        0,
        tzinfo=UTC,
    )

    assert result.id == profile.id
    assert result.display_name == "Student"
    assert result.timezone == "America/Chicago"
    assert result.preferences.default_missing_policy == policy

    assert result.created_at == expected_timestamp
    assert result.updated_at == expected_timestamp

    assert result.created_at.tzinfo is UTC
    assert result.updated_at.tzinfo is UTC

    if has_consent:
        assert result.ai_consent_at == expected_timestamp
        assert result.ai_consent_at is not None
        assert result.ai_consent_at.tzinfo is UTC
    else:
        assert result.ai_consent_at is None


@pytest.mark.parametrize(
    "preferences",
    [
        {},
        {"default_missing_policy": None},
        {"default_missing_policy": "invalid"},
    ],
)
def test_to_profile_data_rejects_invalid_policy(
    profile: Profile,
    preferences: dict[str, object],
) -> None:
    profile.preferences = preferences

    with pytest.raises(
        RuntimeError,
        match="invalid missing-work policy",
    ):
        to_profile_data(profile)
