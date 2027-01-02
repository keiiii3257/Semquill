from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from pydantic import ValidationError

from semquill.api.schemas.course import (
    CourseCreateRequest,
    CoursePatch,
    CourseResponse,
)
from semquill.application.course_types import (
    CourseCreate,
    CourseData,
)

TERM_ID = UUID("00000000-0000-4000-8000-000000000001")
COURSE_ID = UUID("00000000-0000-4000-8000-000000000002")

VALID_CREATE: dict[str, object] = {
    "term_id": str(TERM_ID),
    "code": "CS 373",
    "title": "Software Engineering",
}


def test_course_create_defaults() -> None:
    request = CourseCreateRequest.model_validate(VALID_CREATE)

    assert request.to_create() == CourseCreate(
        term_id=TERM_ID,
        code="CS 373",
        title="Software Engineering",
        instructor=None,
        color="#64748B",
        credit_hours=None,
        missing_policy="inherit",
    )


def test_course_create_normalization() -> None:
    request = CourseCreateRequest.model_validate(
        {
            **VALID_CREATE,
            "code": "  CS 373  ",
            "title": "  Software Engineering  ",
            "instructor": "  Glenn Downing  ",
            "color": "#bf5700",
            "credit_hours": 3.0,
            "missing_policy": "exclude",
        }
    )

    assert request.to_create() == CourseCreate(
        term_id=TERM_ID,
        code="CS 373",
        title="Software Engineering",
        instructor="Glenn Downing",
        color="#BF5700",
        credit_hours=Decimal("3.0"),
        missing_policy="exclude",
    )


@pytest.mark.parametrize(
    "field",
    ["term_id", "code", "title"],
)
def test_course_create_requires_fields(field: str) -> None:
    data = VALID_CREATE.copy()
    del data[field]

    with pytest.raises(ValidationError):
        CourseCreateRequest.model_validate(data)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("term_id", "not-a-uuid"),
        ("term_id", None),
        ("term_id", 123),
        ("code", ""),
        ("code", "   "),
        ("code", "X" * 31),
        ("code", "CS\n373"),
        ("code", 373),
        ("title", ""),
        ("title", "X" * 201),
        ("title", "Software\x00Engineering"),
        ("title", None),
        ("instructor", ""),
        ("instructor", "X" * 101),
        ("instructor", "Glenn\tDowning"),
        ("color", "red"),
        ("color", "#FFF"),
        ("color", "#GG0000"),
        ("color", None),
        ("missing_policy", "unknown"),
        ("missing_policy", None),
    ],
)
def test_course_create_rejects_invalid_fields(
    field: str,
    value: object,
) -> None:
    with pytest.raises(ValidationError):
        CourseCreateRequest.model_validate(
            {
                **VALID_CREATE,
                field: value,
            }
        )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, Decimal("0.0")),
        (3, Decimal("3.0")),
        (3.5, Decimal("3.5")),
        ("3.00", Decimal("3.0")),
        ("99.9", Decimal("99.9")),
        (99.9, Decimal("99.9")),
        (None, None),
    ],
)
def test_course_create_accepts_credit_hours(
    value: object,
    expected: Decimal | None,
) -> None:
    request = CourseCreateRequest.model_validate(
        {
            **VALID_CREATE,
            "credit_hours": value,
        }
    )

    assert request.credit_hours == expected


@pytest.mark.parametrize(
    "value",
    [
        -1,
        100,
        3.55,
        "3.55",
        True,
        False,
        "NaN",
        "Infinity",
        float("nan"),
        float("inf"),
        "",
        "three",
        [],
        {},
    ],
)
def test_course_create_rejects_invalid_credit_hours(
    value: object,
) -> None:
    with pytest.raises(ValidationError):
        CourseCreateRequest.model_validate(
            {
                **VALID_CREATE,
                "credit_hours": value,
            }
        )


@pytest.mark.parametrize(
    "field",
    [
        "id",
        "user_id",
        "version",
        "created_at",
        "updated_at",
        "deleted_at",
        "archived_at",
    ],
)
def test_course_create_rejects_read_only_fields(
    field: str,
) -> None:
    with pytest.raises(ValidationError):
        CourseCreateRequest.model_validate(
            {
                **VALID_CREATE,
                field: None,
            }
        )


def test_course_patch_empty() -> None:
    assert CoursePatch().to_update() == {}


def test_course_patch_only_supplied_fields() -> None:
    patch = CoursePatch.model_validate(
        {
            "title": "  Algorithms  ",
            "credit_hours": 3.5,
        }
    )

    assert patch.to_update() == {
        "title": "Algorithms",
        "credit_hours": Decimal("3.5"),
    }


def test_course_patch_clears_nullable_fields() -> None:
    patch = CoursePatch(
        instructor=None,
        credit_hours=None,
    )

    assert patch.to_update() == {
        "instructor": None,
        "credit_hours": None,
    }


def test_course_patch_moves_course() -> None:
    patch = CoursePatch.model_validate({"term_id": str(TERM_ID)})

    assert patch.to_update() == {
        "term_id": TERM_ID,
    }


@pytest.mark.parametrize("archived", [True, False])
def test_course_patch_archive_state(
    archived: bool,
) -> None:
    patch = CoursePatch(archived=archived)

    assert patch.to_update() == {
        "archived": archived,
    }


@pytest.mark.parametrize(
    "field",
    [
        "term_id",
        "code",
        "title",
        "color",
        "missing_policy",
        "archived",
    ],
)
def test_course_patch_rejects_null_required_fields(
    field: str,
) -> None:
    with pytest.raises(ValidationError):
        CoursePatch.model_validate({field: None})


@pytest.mark.parametrize(
    "field",
    [
        "id",
        "user_id",
        "version",
        "created_at",
        "updated_at",
        "deleted_at",
        "archived_at",
    ],
)
def test_course_patch_rejects_read_only_fields(
    field: str,
) -> None:
    with pytest.raises(ValidationError):
        CoursePatch.model_validate({field: None})


def test_course_patch_rejects_non_boolean_archive_state() -> None:
    with pytest.raises(ValidationError):
        CoursePatch.model_validate({"archived": "true"})


def test_course_response_serialization() -> None:
    timestamp = datetime.now(UTC)

    course = CourseData(
        id=COURSE_ID,
        term_id=TERM_ID,
        code="CS 373",
        title="Software Engineering",
        instructor=None,
        color="#64748B",
        credit_hours=Decimal("3.0"),
        missing_policy="inherit",
        archived_at=None,
        version=1,
        created_at=timestamp,
        updated_at=timestamp,
    )

    response = CourseResponse.model_validate(
        course,
        from_attributes=True,
    )

    body = response.model_dump(mode="json")

    assert body["id"] == str(COURSE_ID)
    assert body["term_id"] == str(TERM_ID)
    assert body["credit_hours"] == "3.0"
    assert body["version"] == 1
    assert "user_id" not in body
    assert "deleted_at" not in body
