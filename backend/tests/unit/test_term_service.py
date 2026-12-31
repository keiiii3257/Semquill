from datetime import UTC, date, datetime
from uuid import UUID

import pytest

from semquill.application.term_service import (
    build_term_changes,
    check_term_version,
    normalize_term_name,
    to_term_data,
    validate_term_dates,
    validate_term_timezone,
)
from semquill.application.term_types import (
    InvalidTermData,
    TermUpdate,
    TermVersionConflict,
)
from semquill.db.models import Term
from semquill.db.queries.terms import TermChanges

NOW = datetime(2027, 1, 11, 12, 0, tzinfo=UTC)


@pytest.fixture
def term() -> Term:
    return Term(
        id=UUID("00000000-0000-4000-8000-000000000001"),
        user_id=UUID("00000000-0000-4000-8000-000000000002"),
        name="Spring 2027",
        start_date=date(2027, 1, 11),
        end_date=date(2027, 5, 7),
        timezone="America/Chicago",
        archived_at=None,
        deleted_at=None,
        version=1,
        created_at=NOW,
        updated_at=NOW,
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Spring 2027", "Spring 2027"),
        ("  Spring 2027  ", "Spring 2027"),
        ("Học kỳ mùa xuân", "Học kỳ mùa xuân"),
        ("x" * 100, "x" * 100),
    ],
)
def test_normalize_term_name(
    name: str,
    expected: str,
) -> None:
    assert normalize_term_name(name) == expected


@pytest.mark.parametrize(
    "name",
    [
        "",
        "   ",
        "x" * 101,
        "Spring\n2027",
        "Spring\x00",
    ],
)
def test_invalid_term_name(name: str) -> None:
    with pytest.raises(InvalidTermData) as error:
        normalize_term_name(name)

    assert error.value.field_name == "name"


@pytest.mark.parametrize(
    "timezone",
    [
        "UTC",
        "America/Chicago",
        "Asia/Ho_Chi_Minh",
    ],
)
def test_valid_term_timezone(timezone: str) -> None:
    assert validate_term_timezone(timezone) == timezone


@pytest.mark.parametrize(
    "timezone",
    [
        "",
        "Invalid/Timezone",
        " America/Chicago ",
        "x" * 256,
    ],
)
def test_invalid_term_timezone(timezone: str) -> None:
    with pytest.raises(InvalidTermData) as error:
        validate_term_timezone(timezone)

    assert error.value.field_name == "timezone"


def test_valid_term_dates() -> None:
    validate_term_dates(
        date(2027, 1, 11),
        date(2027, 5, 7),
    )


@pytest.mark.parametrize(
    "end_date",
    [
        date(2027, 1, 11),
        date(2027, 1, 10),
    ],
)
def test_invalid_term_dates(end_date: date) -> None:
    with pytest.raises(InvalidTermData) as error:
        validate_term_dates(
            date(2027, 1, 11),
            end_date,
        )

    assert error.value.field_name == "end_date"


@pytest.mark.parametrize(
    ("patch", "expected"),
    [
        ({}, {}),
        ({"name": "Spring 2027"}, {}),
        ({"name": "  Spring 2027  "}, {}),
        (
            {"name": "Spring Semester"},
            {"name": "Spring Semester"},
        ),
        (
            {"timezone": "Asia/Ho_Chi_Minh"},
            {"timezone": "Asia/Ho_Chi_Minh"},
        ),
        (
            {"end_date": date(2027, 6, 1)},
            {"end_date": date(2027, 6, 1)},
        ),
        (
            {"archived": True},
            {"archived_at": NOW},
        ),
        ({"archived": False}, {}),
    ],
)
def test_build_term_changes(
    term: Term,
    patch: TermUpdate,
    expected: TermChanges,
) -> None:
    assert (
        build_term_changes(
            term,
            patch,
            now=NOW,
        )
        == expected
    )

    assert term.name == "Spring 2027"
    assert term.archived_at is None
    assert term.version == 1


def test_build_term_changes_restore(term: Term) -> None:
    term.archived_at = NOW

    assert build_term_changes(
        term,
        {"archived": False},
        now=NOW,
    ) == {"archived_at": None}


def test_build_term_changes_already_archived(
    term: Term,
) -> None:
    term.archived_at = NOW

    assert (
        build_term_changes(
            term,
            {"archived": True},
            now=NOW,
        )
        == {}
    )


def test_build_term_changes_invalid_merged_dates(
    term: Term,
) -> None:
    with pytest.raises(InvalidTermData):
        build_term_changes(
            term,
            {"start_date": date(2027, 6, 1)},
            now=NOW,
        )


@pytest.mark.parametrize("expected_version", [None, 1])
def test_matching_term_version(
    term: Term,
    expected_version: int | None,
) -> None:
    check_term_version(term, expected_version)


def test_stale_term_version(term: Term) -> None:
    term.version = 2

    with pytest.raises(TermVersionConflict):
        check_term_version(term, 1)


def test_to_term_data(term: Term) -> None:
    data = to_term_data(term)

    assert data.id == term.id
    assert data.name == term.name
    assert data.start_date == term.start_date
    assert data.end_date == term.end_date
    assert data.timezone == term.timezone
    assert data.version == 1
    assert data.archived_at is None

    assert data.created_at.tzinfo is UTC
    assert data.updated_at.tzinfo is UTC
