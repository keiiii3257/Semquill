from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, TypedDict
from uuid import UUID

CourseMissingPolicy = Literal["inherit", "zero", "exclude"]

DEFAULT_COURSE_COLOR = "#64748B"


@dataclass(frozen=True, slots=True)
class CourseCreate:
    term_id: UUID
    code: str
    title: str
    instructor: str | None = None
    color: str = DEFAULT_COURSE_COLOR
    credit_hours: Decimal | None = None
    missing_policy: CourseMissingPolicy = "inherit"


class CourseUpdate(TypedDict, total=False):
    term_id: UUID
    code: str
    title: str
    instructor: str | None
    color: str
    credit_hours: Decimal | None
    missing_policy: CourseMissingPolicy
    archived: bool


@dataclass(frozen=True, slots=True)
class CourseData:
    id: UUID
    term_id: UUID
    code: str
    title: str
    instructor: str | None
    color: str
    credit_hours: Decimal | None
    missing_policy: CourseMissingPolicy
    archived_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class CoursePage:
    data: tuple[CourseData, ...]
    next_cursor: str | None


class CourseNotFound(Exception):
    """The requested course is not accessible."""


class CourseTermNotFound(Exception):
    """The requested parent term is not accessible."""


class CourseTermArchived(Exception):
    """A course cannot be created or moved into an archived term."""


class CourseCodeConflict(Exception):
    """The course code is already reserved within the term."""


class CourseVersionConflict(Exception):
    """The supplied version does not match the stored version."""


class InvalidCourseData(ValueError):
    """A course violates an application validation rule."""

    def __init__(self, field_name: str, detail: str) -> None:
        super().__init__(detail)

        self.field_name = field_name
        self.detail = detail


class InvalidCourseQuery(ValueError):
    """A course listing query is invalid."""
