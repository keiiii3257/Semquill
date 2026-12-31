import re
from datetime import date
from typing import Annotated
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
)

from semquill.application.term_service import (
    normalize_term_name,
    validate_term_timezone,
)
from semquill.application.term_types import (
    TermCreate,
    TermUpdate,
)

DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def parse_term_date(value: object) -> date:
    """Require a calendar date in YYYY-MM-DD format."""
    if not isinstance(value, str) or DATE_PATTERN.fullmatch(value) is None:
        raise ValueError(
            "Date must use YYYY-MM-DD format.",
        )

    return date.fromisoformat(value)


def parse_term_name(value: object) -> str:
    """Normalize a supplied term name."""
    if not isinstance(value, str):
        raise ValueError("Term name must be a string.")

    return normalize_term_name(value)


TermDate = Annotated[
    date,
    BeforeValidator(parse_term_date),
]

TermName = Annotated[
    str,
    StringConstraints(
        min_length=1,
        max_length=100,
    ),
    BeforeValidator(parse_term_name),
]

TermTimezone = Annotated[
    str,
    StringConstraints(
        min_length=1,
        max_length=255,
    ),
    AfterValidator(validate_term_timezone),
]


class TermCreateRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    name: TermName
    start_date: TermDate
    end_date: TermDate
    timezone: TermTimezone

    def to_create(self) -> TermCreate:
        """Convert the request into application data."""
        return TermCreate(
            name=self.name,
            start_date=self.start_date,
            end_date=self.end_date,
            timezone=self.timezone,
        )


class TermPatch(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    name: TermName = Field(
        default_factory=str,
        description="Omit to preserve the existing name.",
    )

    start_date: TermDate = Field(
        default_factory=lambda: date(2000, 1, 1),
        description="Omit to preserve the existing start date.",
    )

    end_date: TermDate = Field(
        default_factory=lambda: date(2000, 1, 1),
        description="Omit to preserve the existing end date.",
    )

    timezone: TermTimezone = Field(
        default_factory=lambda: "UTC",
        description="Omit to preserve the existing timezone.",
    )

    archived: bool = Field(
        default_factory=bool,
        description="True archives the term; false restores it.",
    )

    def to_update(self) -> TermUpdate:
        """Convert only explicitly supplied fields."""
        update: TermUpdate = {}

        if "name" in self.model_fields_set:
            update["name"] = self.name

        if "start_date" in self.model_fields_set:
            update["start_date"] = self.start_date

        if "end_date" in self.model_fields_set:
            update["end_date"] = self.end_date

        if "timezone" in self.model_fields_set:
            update["timezone"] = self.timezone

        if "archived" in self.model_fields_set:
            update["archived"] = self.archived

        return update


class TermResponse(BaseModel):
    id: UUID
    name: str
    start_date: date
    end_date: date
    timezone: str
    archived_at: AwareDatetime | None
    version: int
    created_at: AwareDatetime
    updated_at: AwareDatetime


class TermListResponse(BaseModel):
    data: list[TermResponse]
    next_cursor: str | None
