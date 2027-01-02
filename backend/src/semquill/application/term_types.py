from dataclasses import dataclass
from datetime import date, datetime
from typing import TypedDict
from uuid import UUID


@dataclass(frozen=True, slots=True)
class TermCreate:
    name: str
    start_date: date
    end_date: date
    timezone: str


class TermUpdate(TypedDict, total=False):
    name: str
    start_date: date
    end_date: date
    timezone: str
    archived: bool


@dataclass(frozen=True, slots=True)
class TermData:
    id: UUID
    name: str
    start_date: date
    end_date: date
    timezone: str
    archived_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class TermPage:
    data: tuple[TermData, ...]
    next_cursor: str | None


class TermNotFound(Exception):
    """The requested term is not accessible."""


class TermVersionConflict(Exception):
    """The supplied version does not match the stored version."""


class TermHasCourses(Exception):
    """The term cannot be deleted while it contains courses."""


class InvalidTermData(ValueError):
    """A term violates an application validation rule."""

    def __init__(self, field_name: str, detail: str) -> None:
        super().__init__(detail)

        self.field_name = field_name
        self.detail = detail


class InvalidTermQuery(ValueError):
    """A term listing query is invalid."""
