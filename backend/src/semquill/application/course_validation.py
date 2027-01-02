import re
from decimal import Decimal, InvalidOperation
from unicodedata import category

from semquill.application.course_types import (
    CourseMissingPolicy,
    InvalidCourseData,
)

COLOR_PATTERN = re.compile(r"#[0-9A-Fa-f]{6}")

DECIMAL_PATTERN = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?")


def normalize_course_text(
    value: object,
    *,
    field_name: str,
    label: str,
    max_length: int,
) -> str:
    """Validate and normalize a human-entered course field."""
    if not isinstance(value, str):
        raise InvalidCourseData(
            field_name,
            f"{label} must be a string.",
        )

    if any(category(character) == "Cc" for character in value):
        raise InvalidCourseData(
            field_name,
            f"{label} cannot contain control characters.",
        )

    normalized = value.strip()

    if not 1 <= len(normalized) <= max_length:
        raise InvalidCourseData(
            field_name,
            f"{label} must contain between 1 and {max_length} characters.",
        )

    return normalized


def normalize_course_code(value: object) -> str:
    return normalize_course_text(
        value,
        field_name="code",
        label="Course code",
        max_length=30,
    )


def normalize_course_title(value: object) -> str:
    return normalize_course_text(
        value,
        field_name="title",
        label="Course title",
        max_length=200,
    )


def normalize_course_instructor(value: object) -> str:
    return normalize_course_text(
        value,
        field_name="instructor",
        label="Instructor",
        max_length=100,
    )


def normalize_course_color(value: object) -> str:
    normalized = normalize_course_text(
        value,
        field_name="color",
        label="Course color",
        max_length=7,
    )

    if COLOR_PATTERN.fullmatch(normalized) is None:
        raise InvalidCourseData(
            "color",
            "Course color must use hexadecimal RGB format #RRGGBB.",
        )

    return normalized.upper()


def normalize_credit_hours(value: object) -> Decimal:
    """Validate credit hours without silently rounding."""
    if isinstance(value, bool) or not isinstance(
        value,
        (str, int, float, Decimal),
    ):
        raise InvalidCourseData(
            "credit_hours",
            "Credit hours must be a decimal number.",
        )

    if isinstance(value, str) and DECIMAL_PATTERN.fullmatch(value) is None:
        raise InvalidCourseData(
            "credit_hours",
            "Credit hours must be a decimal number.",
        )

    try:
        credit_hours = Decimal(str(value))

    except InvalidOperation as error:
        raise InvalidCourseData(
            "credit_hours",
            "Credit hours must be a valid decimal number.",
        ) from error

    if not credit_hours.is_finite() or not (
        Decimal("0") <= credit_hours <= Decimal("99.9")
    ):
        raise InvalidCourseData(
            "credit_hours",
            "Credit hours must be between 0 and 99.9.",
        )

    normalized = credit_hours.quantize(Decimal("0.1"))

    if normalized != credit_hours:
        raise InvalidCourseData(
            "credit_hours",
            "Credit hours must have at most one decimal place.",
        )

    if normalized.is_zero():
        return Decimal("0.0")

    return normalized


def validate_course_missing_policy(
    value: object,
) -> CourseMissingPolicy:
    """Validate a course-level missing-work policy."""
    if isinstance(value, str):
        if value == "inherit":
            return "inherit"

        if value == "zero":
            return "zero"

        if value == "exclude":
            return "exclude"

    raise InvalidCourseData(
        "missing_policy",
        "Missing policy must be inherit, zero, or exclude.",
    )
