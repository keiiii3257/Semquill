from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
)

from semquill.application.course_types import (
    DEFAULT_COURSE_COLOR,
    CourseCreate,
    CourseMissingPolicy,
    CourseUpdate,
)
from semquill.application.course_validation import (
    normalize_course_code,
    normalize_course_color,
    normalize_course_instructor,
    normalize_course_title,
    normalize_credit_hours,
)


def parse_course_term_id(value: object) -> UUID:
    """Parse a supplied parent term identifier."""
    if isinstance(value, UUID):
        return value

    if not isinstance(value, str):
        raise ValueError("Term ID must be a UUID.")

    return UUID(value)


CourseTermId = Annotated[
    UUID,
    BeforeValidator(parse_course_term_id),
]

CourseCode = Annotated[
    str,
    StringConstraints(min_length=1, max_length=30),
    BeforeValidator(normalize_course_code),
]

CourseTitle = Annotated[
    str,
    StringConstraints(min_length=1, max_length=200),
    BeforeValidator(normalize_course_title),
]

CourseInstructor = Annotated[
    str,
    StringConstraints(min_length=1, max_length=100),
    BeforeValidator(normalize_course_instructor),
]

CourseColor = Annotated[
    str,
    StringConstraints(pattern=r"^#[0-9A-Fa-f]{6}$"),
    BeforeValidator(normalize_course_color),
]

CreditHours = Annotated[
    Decimal,
    Field(
        ge=Decimal("0"),
        le=Decimal("99.9"),
        max_digits=3,
        decimal_places=1,
    ),
    BeforeValidator(normalize_credit_hours),
]


class CourseCreateRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    term_id: CourseTermId
    code: CourseCode
    title: CourseTitle
    instructor: CourseInstructor | None = None
    color: CourseColor = DEFAULT_COURSE_COLOR
    credit_hours: CreditHours | None = None
    missing_policy: CourseMissingPolicy = "inherit"

    def to_create(self) -> CourseCreate:
        """Convert the request into application data."""
        return CourseCreate(
            term_id=self.term_id,
            code=self.code,
            title=self.title,
            instructor=self.instructor,
            color=self.color,
            credit_hours=self.credit_hours,
            missing_policy=self.missing_policy,
        )


class CoursePatch(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    term_id: CourseTermId = Field(
        default_factory=lambda: UUID(int=0),
        description="Omit to preserve the current term.",
    )

    code: CourseCode = Field(
        default_factory=str,
        description="Omit to preserve the existing course code.",
    )

    title: CourseTitle = Field(
        default_factory=str,
        description="Omit to preserve the existing course title.",
    )

    instructor: CourseInstructor | None = Field(
        default=None,
        description="Omit to preserve; null clears the instructor.",
    )

    color: CourseColor = Field(
        default=DEFAULT_COURSE_COLOR,
        description="Omit to preserve the existing course color.",
    )

    credit_hours: CreditHours | None = Field(
        default=None,
        description="Omit to preserve; null clears credit hours.",
    )

    missing_policy: CourseMissingPolicy = Field(
        default="inherit",
        description="Omit to preserve the existing missing-work policy.",
    )

    archived: bool = Field(
        default=False,
        description="True archives the course; false restores it.",
    )

    def to_update(self) -> CourseUpdate:
        """Convert only explicitly supplied fields."""
        update: CourseUpdate = {}

        if "term_id" in self.model_fields_set:
            update["term_id"] = self.term_id

        if "code" in self.model_fields_set:
            update["code"] = self.code

        if "title" in self.model_fields_set:
            update["title"] = self.title

        if "instructor" in self.model_fields_set:
            update["instructor"] = self.instructor

        if "color" in self.model_fields_set:
            update["color"] = self.color

        if "credit_hours" in self.model_fields_set:
            update["credit_hours"] = self.credit_hours

        if "missing_policy" in self.model_fields_set:
            update["missing_policy"] = self.missing_policy

        if "archived" in self.model_fields_set:
            update["archived"] = self.archived

        return update


class CourseResponse(BaseModel):
    id: UUID
    term_id: UUID
    code: str
    title: str
    instructor: str | None
    color: str
    credit_hours: Decimal | None
    missing_policy: CourseMissingPolicy
    archived_at: AwareDatetime | None
    version: int
    created_at: AwareDatetime
    updated_at: AwareDatetime


class CourseListResponse(BaseModel):
    data: list[CourseResponse]
    next_cursor: str | None
