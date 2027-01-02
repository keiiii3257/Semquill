from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy.exc import IntegrityError

from semquill.application.course_service import (
    build_course_changes,
    check_course_version,
    is_course_code_conflict,
    to_course_data,
    validate_course_destination,
)
from semquill.application.course_types import (
    CourseTermArchived,
    CourseTermNotFound,
    CourseVersionConflict,
    InvalidCourseData,
)
from semquill.db.models import Course, Term

USER_ID = UUID("00000000-0000-4000-8000-000000000001")
TERM_ID = UUID("00000000-0000-4000-8000-000000000002")
COURSE_ID = UUID("00000000-0000-4000-8000-000000000003")
OTHER_TERM_ID = UUID("00000000-0000-4000-8000-000000000004")

NOW = datetime(2027, 1, 11, 12, 0, tzinfo=UTC)


@pytest.fixture
def course() -> Course:
    return Course(
        id=COURSE_ID,
        user_id=USER_ID,
        term_id=TERM_ID,
        code="CS 373",
        title="Software Engineering",
        instructor="Glenn Downing",
        color="#BF5700",
        credit_hours=Decimal("3.0"),
        missing_policy="inherit",
        archived_at=None,
        deleted_at=None,
        version=3,
        created_at=NOW,
        updated_at=NOW,
    )


def test_build_course_changes_empty(
    course: Course,
) -> None:
    assert (
        build_course_changes(
            course,
            {},
            now=NOW,
        )
        == {}
    )


def test_build_course_changes_unchanged(
    course: Course,
) -> None:
    changes = build_course_changes(
        course,
        {
            "term_id": TERM_ID,
            "code": "  CS 373  ",
            "title": "  Software Engineering  ",
            "instructor": " Glenn Downing ",
            "color": "#bf5700",
            "credit_hours": Decimal("3.00"),
            "missing_policy": "inherit",
            "archived": False,
        },
        now=NOW,
    )

    assert changes == {}


def test_build_course_changes_normalizes_fields(
    course: Course,
) -> None:
    changes = build_course_changes(
        course,
        {
            "code": "  CS 331  ",
            "title": "  Algorithms  ",
            "instructor": "  New Instructor  ",
            "color": "#abcdef",
            "credit_hours": Decimal("4"),
            "missing_policy": "exclude",
        },
        now=NOW,
    )

    assert changes == {
        "code": "CS 331",
        "title": "Algorithms",
        "instructor": "New Instructor",
        "color": "#ABCDEF",
        "credit_hours": Decimal("4.0"),
        "missing_policy": "exclude",
    }

    # Change construction must not mutate the ORM object.
    assert course.code == "CS 373"
    assert course.title == "Software Engineering"
    assert course.version == 3


def test_build_course_changes_clears_nullable_fields(
    course: Course,
) -> None:
    assert build_course_changes(
        course,
        {
            "instructor": None,
            "credit_hours": None,
        },
        now=NOW,
    ) == {
        "instructor": None,
        "credit_hours": None,
    }


def test_build_course_changes_moves_course(
    course: Course,
) -> None:
    assert build_course_changes(
        course,
        {"term_id": OTHER_TERM_ID},
        now=NOW,
    ) == {
        "term_id": OTHER_TERM_ID,
    }

    assert course.term_id == TERM_ID


def test_build_course_changes_archives_course(
    course: Course,
) -> None:
    assert build_course_changes(
        course,
        {"archived": True},
        now=NOW,
    ) == {
        "archived_at": NOW,
    }

    assert course.archived_at is None


def test_build_course_changes_restores_course(
    course: Course,
) -> None:
    course.archived_at = NOW

    assert build_course_changes(
        course,
        {"archived": False},
        now=NOW,
    ) == {
        "archived_at": None,
    }


def test_build_course_changes_already_archived(
    course: Course,
) -> None:
    course.archived_at = NOW

    assert (
        build_course_changes(
            course,
            {"archived": True},
            now=NOW,
        )
        == {}
    )


@pytest.mark.parametrize(
    "code",
    ["", " ", "CS\n373", "X" * 31],
)
def test_build_course_changes_rejects_invalid_code(
    course: Course,
    code: str,
) -> None:
    with pytest.raises(InvalidCourseData) as error:
        build_course_changes(
            course,
            {"code": code},
            now=NOW,
        )

    assert error.value.field_name == "code"


def test_build_course_changes_rejects_invalid_credit_hours(
    course: Course,
) -> None:
    with pytest.raises(InvalidCourseData):
        build_course_changes(
            course,
            {"credit_hours": Decimal("3.55")},
            now=NOW,
        )


def test_check_course_version_matches(
    course: Course,
) -> None:
    check_course_version(course, 3)


def test_check_course_version_optional(
    course: Course,
) -> None:
    check_course_version(course, None)


@pytest.mark.parametrize("version", [1, 2, 4])
def test_check_course_version_conflict(
    course: Course,
    version: int,
) -> None:
    with pytest.raises(CourseVersionConflict):
        check_course_version(
            course,
            version,
        )


def test_validate_course_destination_active() -> None:
    term = Term(archived_at=None)

    validate_course_destination(term)


def test_validate_course_destination_missing() -> None:
    with pytest.raises(CourseTermNotFound):
        validate_course_destination(None)


def test_validate_course_destination_archived() -> None:
    term = Term(archived_at=NOW)

    with pytest.raises(CourseTermArchived):
        validate_course_destination(term)


def test_to_course_data(
    course: Course,
) -> None:
    result = to_course_data(course)

    assert result.id == COURSE_ID
    assert result.term_id == TERM_ID
    assert result.code == "CS 373"
    assert result.title == "Software Engineering"
    assert result.credit_hours == Decimal("3.0")
    assert result.missing_policy == "inherit"
    assert result.version == 3
    assert result.archived_at is None

    assert not hasattr(result, "user_id")
    assert not hasattr(result, "deleted_at")


def test_to_course_data_normalizes_timezone(
    course: Course,
) -> None:
    local_timezone = timezone(timedelta(hours=-6))

    course.created_at = NOW.astimezone(local_timezone)
    course.updated_at = NOW.astimezone(local_timezone)
    course.archived_at = NOW.astimezone(local_timezone)

    result = to_course_data(course)

    assert result.created_at.tzinfo is UTC
    assert result.updated_at.tzinfo is UTC
    assert result.archived_at is not None
    assert result.archived_at.tzinfo is UTC


class SyntheticDatabaseError(Exception):
    def __init__(
        self,
        sqlstate: str,
        constraint_name: str,
    ) -> None:
        super().__init__("Synthetic database error")

        self.sqlstate = sqlstate
        self.diag = SimpleNamespace(
            constraint_name=constraint_name,
        )


@pytest.mark.parametrize(
    ("sqlstate", "constraint_name", "expected"),
    [
        ("23505", "uq_courses_user_term_code", True),
        ("23505", "pk_courses", False),
        ("23503", "fk_courses_terms", False),
        ("23514", "ck_courses_color_format", False),
    ],
)
def test_is_course_code_conflict(
    sqlstate: str,
    constraint_name: str,
    expected: bool,
) -> None:
    error = IntegrityError(
        "INSERT INTO courses",
        {},
        SyntheticDatabaseError(
            sqlstate,
            constraint_name,
        ),
    )

    assert is_course_code_conflict(error) is expected


def test_is_course_code_conflict_without_diagnostics() -> None:
    error = IntegrityError(
        None,
        None,
        ValueError("Unknown error"),
    )

    assert not is_course_code_conflict(error)
