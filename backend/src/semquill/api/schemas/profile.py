from functools import lru_cache
from typing import Annotated
from unicodedata import category
from uuid import UUID
from zoneinfo import available_timezones

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from semquill.application.profile_types import (
    MissingPolicy,
    ProfilePreferencesUpdate,
    ProfileUpdate,
)

DisplayName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=100,
    ),
]

TimezoneName = Annotated[
    str,
    StringConstraints(
        min_length=1,
        max_length=255,
    ),
]


@lru_cache(maxsize=1)
def valid_timezone_names() -> frozenset[str]:
    """Return the available IANA timezone identifiers."""
    return frozenset(available_timezones())


class ProfilePreferencesResponse(BaseModel):
    default_missing_policy: MissingPolicy


class ProfileResponse(BaseModel):
    id: UUID
    display_name: str | None
    timezone: str
    preferences: ProfilePreferencesResponse
    ai_consent_at: AwareDatetime | None
    created_at: AwareDatetime
    updated_at: AwareDatetime


class ProfilePreferencesPatch(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    default_missing_policy: MissingPolicy = Field(
        default="zero",
        description="Omit to preserve the existing preference.",
    )


class ProfilePatch(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    display_name: DisplayName | None = Field(
        default=None,
        description="Omit to preserve; null clears the display name.",
    )

    timezone: TimezoneName = Field(
        default="UTC",
        description="IANA timezone identifier. Omit to preserve.",
    )

    preferences: ProfilePreferencesPatch = Field(
        default_factory=ProfilePreferencesPatch,
        description="Preferences to merge into existing settings.",
    )

    @field_validator("display_name")
    @classmethod
    def validate_display_name(
        cls,
        value: str | None,
    ) -> str | None:
        if value is not None and any(
            category(character) == "Cc" for character in value
        ):
            raise ValueError("Display name cannot contain control characters.")

        return value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        if value not in valid_timezone_names():
            raise ValueError("Timezone must be a valid IANA timezone identifier.")

        return value

    def to_update(self) -> ProfileUpdate:
        """Convert explicitly supplied fields into application data."""
        update: ProfileUpdate = {}

        if "display_name" in self.model_fields_set:
            update["display_name"] = self.display_name

        if "timezone" in self.model_fields_set:
            update["timezone"] = self.timezone

        if "preferences" in self.model_fields_set:
            preferences: ProfilePreferencesUpdate = {}

            if "default_missing_policy" in self.preferences.model_fields_set:
                preferences["default_missing_policy"] = (
                    self.preferences.default_missing_policy
                )

            update["preferences"] = preferences

        return update
