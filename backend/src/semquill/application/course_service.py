from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from semquill.application.course_types import (
    CourseCodeConflict,
    CourseCreate,
    CourseData,
    CourseNotFound,
    CoursePage,
    CourseTermArchived,
    CourseTermNotFound,
    CourseUpdate,
    CourseVersionConflict,
    InvalidCourseQuery,
)
from semquill.application.course_validation import (
    normalize_course_code,
    normalize_course_color,
    normalize_course_instructor,
    normalize_course_title,
    normalize_credit_hours,
    validate_course_missing_policy,
)
from semquill.db.models import Course, Term
from semquill.db.queries.courses import (
    CourseChanges,
    course_code_exists,
    create_course,
    get_course,
    list_courses,
    update_course,
)
from semquill.db.queries.terms import get_term
from semquill.db.session import Database
from semquill.domain.course_pagination import (
    CourseCursor,
    InvalidCourseCursor,
    decode_course_cursor,
    encode_course_cursor,
)


def to_course_data(course: Course) -> CourseData:
    """Convert a database course into application data."""
    return CourseData(
        id=course.id,
        term_id=course.term_id,
        code=course.code,
        title=course.title,
        instructor=course.instructor,
        color=course.color,
        credit_hours=course.credit_hours,
        missing_policy=validate_course_missing_policy(
            course.missing_policy,
        ),
        archived_at=(
            course.archived_at.astimezone(UTC)
            if course.archived_at is not None
            else None
        ),
        version=course.version,
        created_at=course.created_at.astimezone(UTC),
        updated_at=course.updated_at.astimezone(UTC),
    )


def validate_course_destination(term: Term | None) -> None:
    """Require an accessible, active destination term."""
    if term is None:
        raise CourseTermNotFound()

    if term.archived_at is not None:
        raise CourseTermArchived(
            "Courses cannot be created or moved into archived terms.",
        )


def is_course_code_conflict(error: IntegrityError) -> bool:
    """Identify a violation of the course-code unique index."""
    original = error.orig

    return (
        getattr(original, "sqlstate", None) == "23505"
        and getattr(
            getattr(original, "diag", None),
            "constraint_name",
            None,
        )
        == "uq_courses_user_term_code"
    )


def check_course_version(
    course: Course,
    expected_version: int | None,
) -> None:
    """Reject a stale version when a precondition is supplied."""
    if expected_version is not None and expected_version != course.version:
        raise CourseVersionConflict(
            "The course has been modified.",
        )


def build_course_changes(
    course: Course,
    patch: CourseUpdate,
    *,
    now: datetime,
) -> CourseChanges:
    """Build normalized changes without modifying the original course."""
    changes: CourseChanges = {}

    if "term_id" in patch:
        term_id = patch["term_id"]

        if term_id != course.term_id:
            changes["term_id"] = term_id

    if "code" in patch:
        code = normalize_course_code(patch["code"])

        if code != course.code:
            changes["code"] = code

    if "title" in patch:
        title = normalize_course_title(patch["title"])

        if title != course.title:
            changes["title"] = title

    if "instructor" in patch:
        instructor = (
            normalize_course_instructor(patch["instructor"])
            if patch["instructor"] is not None
            else None
        )

        if instructor != course.instructor:
            changes["instructor"] = instructor

    if "color" in patch:
        color = normalize_course_color(patch["color"])

        if color != course.color:
            changes["color"] = color

    if "credit_hours" in patch:
        credit_hours = (
            normalize_credit_hours(patch["credit_hours"])
            if patch["credit_hours"] is not None
            else None
        )

        if credit_hours != course.credit_hours:
            changes["credit_hours"] = credit_hours

    if "missing_policy" in patch:
        missing_policy = validate_course_missing_policy(
            patch["missing_policy"],
        )

        if missing_policy != course.missing_policy:
            changes["missing_policy"] = missing_policy

    if "archived" in patch:
        if patch["archived"] and course.archived_at is None:
            changes["archived_at"] = now

        elif not patch["archived"] and course.archived_at is not None:
            changes["archived_at"] = None

    return changes


class CourseService:
    """Coordinate authenticated course management operations."""

    def __init__(self, database: Database) -> None:
        self._database = database

    async def create_course(
        self,
        user_id: UUID,
        data: CourseCreate,
    ) -> CourseData:
        """Create a course under a locked, active parent term."""
        code = normalize_course_code(data.code)
        title = normalize_course_title(data.title)

        instructor = (
            normalize_course_instructor(data.instructor)
            if data.instructor is not None
            else None
        )

        color = normalize_course_color(data.color)

        credit_hours = (
            normalize_credit_hours(data.credit_hours)
            if data.credit_hours is not None
            else None
        )

        missing_policy = validate_course_missing_policy(
            data.missing_policy,
        )

        try:
            async with self._database.user_transaction(
                user_id,
            ) as session:
                term = await get_term(
                    session,
                    user_id,
                    data.term_id,
                    for_update=True,
                )

                validate_course_destination(term)

                if await course_code_exists(
                    session,
                    user_id,
                    data.term_id,
                    code,
                ):
                    raise CourseCodeConflict(
                        "The course code is already reserved within the term.",
                    )

                course = await create_course(
                    session,
                    user_id,
                    term_id=data.term_id,
                    code=code,
                    title=title,
                    instructor=instructor,
                    color=color,
                    credit_hours=credit_hours,
                    missing_policy=missing_policy,
                )

                return to_course_data(course)

        except IntegrityError as error:
            if is_course_code_conflict(error):
                raise CourseCodeConflict(
                    "The course code is already reserved within the term.",
                ) from error

            raise

    async def get_course(
        self,
        user_id: UUID,
        course_id: UUID,
    ) -> CourseData:
        """Retrieve an owned, non-deleted course."""
        async with self._database.user_transaction(
            user_id,
        ) as session:
            course = await get_course(
                session,
                user_id,
                course_id,
            )

            if course is None:
                raise CourseNotFound()

            return to_course_data(course)

    async def list_courses(
        self,
        user_id: UUID,
        *,
        term_id: UUID | None = None,
        archived: bool = False,
        limit: int = 50,
        cursor: str | None = None,
    ) -> CoursePage:
        """Retrieve one page of the user's courses."""
        if not 1 <= limit <= 200:
            raise InvalidCourseQuery(
                "Course limit must be between 1 and 200.",
            )

        boundary: CourseCursor | None = None

        if cursor is not None:
            try:
                boundary = decode_course_cursor(
                    cursor,
                    archived=archived,
                    term_id=term_id,
                )

            except InvalidCourseCursor as error:
                raise InvalidCourseQuery(
                    "Invalid course cursor.",
                ) from error

        async with self._database.user_transaction(
            user_id,
        ) as session:
            if term_id is not None:
                term = await get_term(
                    session,
                    user_id,
                    term_id,
                )

                if term is None:
                    raise CourseTermNotFound()

            records = await list_courses(
                session,
                user_id,
                term_id=term_id,
                archived=archived,
                limit=limit,
                cursor=boundary,
            )

            page = records[:limit]

            next_cursor: str | None = None

            if len(records) > limit:
                last = page[-1]

                next_cursor = encode_course_cursor(
                    CourseCursor(
                        created_at=last.created_at,
                        id=last.id,
                        archived=archived,
                        term_id=term_id,
                    )
                )

            return CoursePage(
                data=tuple(to_course_data(course) for course in page),
                next_cursor=next_cursor,
            )

    async def patch_course(
        self,
        user_id: UUID,
        course_id: UUID,
        patch: CourseUpdate,
        *,
        expected_version: int | None = None,
    ) -> CourseData:
        """Apply a partial update under coordinated database locks."""
        try:
            async with self._database.user_transaction(
                user_id,
            ) as session:
                course = await get_course(
                    session,
                    user_id,
                    course_id,
                    for_update=True,
                )

                if course is None:
                    raise CourseNotFound()

                check_course_version(
                    course,
                    expected_version,
                )

                changes = build_course_changes(
                    course,
                    patch,
                    now=datetime.now(UTC),
                )

                destination_term_id = changes.get(
                    "term_id",
                    course.term_id,
                )

                destination_code = changes.get(
                    "code",
                    course.code,
                )

                if "term_id" in changes:
                    parent_ids = sorted(
                        {
                            course.term_id,
                            destination_term_id,
                        }
                    )

                    for parent_id in parent_ids:
                        parent = await get_term(
                            session,
                            user_id,
                            parent_id,
                            for_update=True,
                        )

                        if parent is None:
                            raise CourseTermNotFound()

                        if parent_id == destination_term_id:
                            validate_course_destination(parent)

                if "term_id" in changes or "code" in changes:
                    if await course_code_exists(
                        session,
                        user_id,
                        destination_term_id,
                        destination_code,
                        exclude_course_id=course.id,
                    ):
                        raise CourseCodeConflict(
                            "The course code is already reserved within the term.",
                        )

                if changes:
                    updated = await update_course(
                        session,
                        user_id,
                        course_id,
                        changes,
                    )

                    if updated is None:
                        raise RuntimeError(
                            "Course disappeared during update",
                        )

                    course = updated

                return to_course_data(course)

        except IntegrityError as error:
            if is_course_code_conflict(error):
                raise CourseCodeConflict(
                    "The course code is already reserved within the term.",
                ) from error

            raise

    async def delete_course(
        self,
        user_id: UUID,
        course_id: UUID,
        *,
        hard: bool = False,
        expected_version: int | None = None,
    ) -> None:
        """Archive or logically delete an owned course."""
        async with self._database.user_transaction(
            user_id,
        ) as session:
            course = await get_course(
                session,
                user_id,
                course_id,
                for_update=True,
            )

            if course is None:
                raise CourseNotFound()

            check_course_version(
                course,
                expected_version,
            )

            changes: CourseChanges = {}

            if hard:
                changes["deleted_at"] = datetime.now(UTC)

            elif course.archived_at is None:
                changes["archived_at"] = datetime.now(UTC)

            if changes:
                updated = await update_course(
                    session,
                    user_id,
                    course_id,
                    changes,
                )

                if updated is None:
                    raise RuntimeError(
                        "Course disappeared during deletion",
                    )
