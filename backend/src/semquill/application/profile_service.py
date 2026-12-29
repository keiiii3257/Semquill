from datetime import UTC
from uuid import UUID

from semquill.application.profile_types import (
    MissingPolicy,
    ProfileData,
    ProfilePreferences,
    ProfileUpdate,
)
from semquill.db.models import Profile
from semquill.db.queries.profiles import (
    ProfileChanges,
    get_or_create_profile,
    update_profile,
)
from semquill.db.session import Database


def to_profile_data(profile: Profile) -> ProfileData:
    """Convert a database profile into application data."""
    stored_policy = profile.preferences.get(
        "default_missing_policy",
    )

    missing_policy: MissingPolicy

    if stored_policy == "zero":
        missing_policy = "zero"
    elif stored_policy == "exclude":
        missing_policy = "exclude"
    else:
        raise RuntimeError("Stored profile contains an invalid missing-work policy")

    return ProfileData(
        id=profile.id,
        display_name=profile.display_name,
        timezone=profile.timezone,
        preferences=ProfilePreferences(
            default_missing_policy=missing_policy,
        ),
        ai_consent_at=(
            profile.ai_consent_at.astimezone(UTC)
            if profile.ai_consent_at is not None
            else None
        ),
        created_at=profile.created_at.astimezone(UTC),
        updated_at=profile.updated_at.astimezone(UTC),
    )


def build_profile_changes(
    profile: Profile,
    patch: ProfileUpdate,
) -> ProfileChanges:
    """Merge supplied changes without modifying existing profile data."""
    changes: ProfileChanges = {}

    if "display_name" in patch:
        if patch["display_name"] != profile.display_name:
            changes["display_name"] = patch["display_name"]

    if "timezone" in patch:
        if patch["timezone"] != profile.timezone:
            changes["timezone"] = patch["timezone"]

    if "preferences" in patch:
        preference_patch = patch["preferences"]

        if "default_missing_policy" in preference_patch:
            policy = preference_patch["default_missing_policy"]

            if policy != profile.preferences.get(
                "default_missing_policy",
            ):
                changes["preferences"] = {
                    **profile.preferences,
                    "default_missing_policy": policy,
                }

    return changes


class ProfileService:
    """Coordinate authenticated profile management operations."""

    def __init__(self, database: Database) -> None:
        self._database = database

    async def get_profile(
        self,
        user_id: UUID,
    ) -> ProfileData:
        """Retrieve or initialize the authenticated user's profile."""
        async with self._database.user_transaction(
            user_id,
        ) as session:
            profile = await get_or_create_profile(
                session,
                user_id,
            )

            return to_profile_data(profile)

    async def patch_profile(
        self,
        user_id: UUID,
        patch: ProfileUpdate,
    ) -> ProfileData:
        """Apply a partial profile update in one transaction."""
        async with self._database.user_transaction(
            user_id,
        ) as session:
            profile = await get_or_create_profile(
                session,
                user_id,
                for_update=True,
            )

            changes = build_profile_changes(
                profile,
                patch,
            )

            if changes:
                updated_profile = await update_profile(
                    session,
                    user_id,
                    changes,
                )

                if updated_profile is None:
                    raise RuntimeError("Profile disappeared during update")

                profile = updated_profile

            return to_profile_data(profile)
