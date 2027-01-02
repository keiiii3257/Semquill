from decimal import Decimal

import pytest

from semquill.application.course_types import InvalidCourseData
from semquill.application.course_validation import (
    normalize_course_code,
    normalize_course_color,
    normalize_course_instructor,
    normalize_course_title,
    normalize_credit_hours,
    validate_course_missing_policy,
)


def test_normalize_course_text_fields() -> None:
    assert normalize_course_code("  CS 373  ") == "CS 373"

    assert normalize_course_title("  Software Engineering  ") == "Software Engineering"

    assert normalize_course_instructor("  Glenn Downing  ") == "Glenn Downing"


def test_normalize_course_code_length_boundary() -> None:
    assert normalize_course_code("X" * 30) == "X" * 30

    with pytest.raises(InvalidCourseData) as error:
        normalize_course_code("X" * 31)

    assert error.value.field_name == "code"


def test_normalize_course_title_length_boundary() -> None:
    assert normalize_course_title("X" * 200) == "X" * 200

    with pytest.raises(InvalidCourseData) as error:
        normalize_course_title("X" * 201)

    assert error.value.field_name == "title"


def test_normalize_course_instructor_length_boundary() -> None:
    assert normalize_course_instructor("X" * 100) == "X" * 100

    with pytest.raises(InvalidCourseData) as error:
        normalize_course_instructor("X" * 101)

    assert error.value.field_name == "instructor"


@pytest.mark.parametrize(
    "value",
    ["", " ", "CS\n373", "CS\t373", "CS\x00373", None, 373],
)
def test_normalize_invalid_course_code(
    value: object,
) -> None:
    with pytest.raises(InvalidCourseData) as error:
        normalize_course_code(value)

    assert error.value.field_name == "code"


def test_normalize_course_color() -> None:
    assert normalize_course_color("#bf5700") == "#BF5700"


@pytest.mark.parametrize(
    "value",
    ["red", "#FFF", "#GG0000", "#1234567", None],
)
def test_normalize_invalid_course_color(
    value: object,
) -> None:
    with pytest.raises(InvalidCourseData) as error:
        normalize_course_color(value)

    assert error.value.field_name == "color"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("3"), Decimal("3.0")),
        (Decimal("3.00"), Decimal("3.0")),
        (Decimal("-0"), Decimal("0.0")),
        (Decimal("99.9"), Decimal("99.9")),
    ],
)
def test_normalize_decimal_credit_hours(
    value: Decimal,
    expected: Decimal,
) -> None:
    result = normalize_credit_hours(value)

    assert result == expected
    assert str(result) == str(expected)


@pytest.mark.parametrize(
    "value",
    [
        Decimal("3.55"),
        Decimal("-1"),
        Decimal("100"),
        Decimal("NaN"),
        Decimal("Infinity"),
    ],
)
def test_normalize_invalid_decimal_credit_hours(
    value: Decimal,
) -> None:
    with pytest.raises(InvalidCourseData) as error:
        normalize_credit_hours(value)

    assert error.value.field_name == "credit_hours"


@pytest.mark.parametrize(
    "value",
    ["inherit", "zero", "exclude"],
)
def test_validate_course_missing_policy(value: str) -> None:
    assert validate_course_missing_policy(value) == value


@pytest.mark.parametrize(
    "value",
    ["", "unknown", "ZERO", None, True, 1],
)
def test_rejects_invalid_course_missing_policy(
    value: object,
) -> None:
    with pytest.raises(InvalidCourseData) as error:
        validate_course_missing_policy(value)

    assert error.value.field_name == "missing_policy"
