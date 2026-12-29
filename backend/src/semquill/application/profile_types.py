from dataclasses import dataclass
from datetime import datetime
from typing import Literal, TypedDict
from uuid import UUID

MissingPolicy = Literal["zero", "exclude"]


class ProfilePreferencesUpdate(TypedDict, total=False):
    default_missing_policy: MissingPolicy


class ProfileUpdate(TypedDict, total=False):
    display_name: str | None
    timezone: str
    preferences: ProfilePreferencesUpdate


@dataclass(frozen=True, slots=True)
class ProfilePreferences:
    default_missing_policy: MissingPolicy


@dataclass(frozen=True, slots=True)
class ProfileData:
    id: UUID
    display_name: str | None
    timezone: str
    preferences: ProfilePreferences
    ai_consent_at: datetime | None
    created_at: datetime
    updated_at: datetime
