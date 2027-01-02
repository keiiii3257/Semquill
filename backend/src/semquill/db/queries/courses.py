from datetime import datetime
from decimal import Decimal
from typing import TypedDict
from uuid import UUID

from sqlalchemy import and_, func, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from semquill.db.models import Course, Term
from semquill.domain.course_pagination import CourseCursor


class CourseChanges(TypedDict, total=False):
    term_id: UUID
    code: str
    title: str
    instructor: str | None
    color: str
    credit_hours: Decimal | None
    missing_policy: str
    archived_at: datetime | None
    deleted_at: datetime | None


async def create_course(
    session: AsyncSession,
    user_id: UUID,
    *,
    term_id: UUID,
    code: str,
    title: str,
    instructor: str | None,
    color: str,
    credit_hours: Decimal | None,
    missing_policy: str,
) -> Course:
    """Create an owned course after the parent term is validated."""
    course = Course(
        user_id=user_id,
        term_id=term_id,
        code=code,
        title=title,
        instructor=instructor,
        color=color,
        credit_hours=credit_hours,
        missing_policy=missing_policy,
    )

    session.add(course)

    await session.flush()
    await session.refresh(course)

    return course


async def get_course(
    session: AsyncSession,
    user_id: UUID,
    course_id: UUID,
    *,
    for_update: bool = False,
) -> Course | None:
    """Retrieve an owned course that has not been deleted."""
    statement = (
        select(Course)
        .join(
            Term,
            and_(
                Course.term_id == Term.id,
                Course.user_id == Term.user_id,
            ),
        )
        .where(
            Course.id == course_id,
            Course.user_id == user_id,
            Course.deleted_at.is_(None),
            Term.deleted_at.is_(None),
        )
    )

    if for_update:
        statement = statement.with_for_update(of=Course)

    statement = statement.execution_options(
        populate_existing=True,
    )

    return await session.scalar(statement)


async def list_courses(
    session: AsyncSession,
    user_id: UUID,
    *,
    term_id: UUID | None = None,
    archived: bool = False,
    limit: int = 50,
    cursor: CourseCursor | None = None,
) -> list[Course]:
    """Retrieve one page plus a possible lookahead record."""
    if not 1 <= limit <= 200:
        raise ValueError("Course limit must be between 1 and 200")

    if cursor is not None and (
        cursor.archived != archived or cursor.term_id != term_id
    ):
        raise ValueError("Cursor filter mismatch")

    statement = (
        select(Course)
        .join(
            Term,
            and_(
                Course.term_id == Term.id,
                Course.user_id == Term.user_id,
            ),
        )
        .where(
            Course.user_id == user_id,
            Course.deleted_at.is_(None),
            Term.deleted_at.is_(None),
        )
    )

    if term_id is not None:
        statement = statement.where(
            Course.term_id == term_id,
        )
    else:
        statement = statement.where(
            Term.archived_at.is_(None),
        )

    if archived:
        statement = statement.where(
            Course.archived_at.is_not(None),
        )
    else:
        statement = statement.where(
            Course.archived_at.is_(None),
        )

    if cursor is not None:
        statement = statement.where(
            tuple_(Course.created_at, Course.id) < tuple_(cursor.created_at, cursor.id)
        )

    statement = (
        statement.order_by(
            Course.created_at.desc(),
            Course.id.desc(),
        )
        .limit(limit + 1)
        .execution_options(populate_existing=True)
    )

    return list(await session.scalars(statement))


async def course_code_exists(
    session: AsyncSession,
    user_id: UUID,
    term_id: UUID,
    code: str,
    *,
    exclude_course_id: UUID | None = None,
) -> bool:
    """Check whether a course code is reserved within a term."""
    statement = select(Course.id).where(
        Course.user_id == user_id,
        Course.term_id == term_id,
        Course.deleted_at.is_(None),
        func.lower(Course.code) == func.lower(code),
    )

    if exclude_course_id is not None:
        statement = statement.where(
            Course.id != exclude_course_id,
        )

    return (await session.scalar(statement.limit(1))) is not None


async def update_course(
    session: AsyncSession,
    user_id: UUID,
    course_id: UUID,
    changes: CourseChanges,
) -> Course | None:
    """Persist changes and increment the course version."""
    if not changes:
        return await get_course(
            session,
            user_id,
            course_id,
        )

    statement = (
        update(Course)
        .where(
            Course.id == course_id,
            Course.user_id == user_id,
            Course.deleted_at.is_(None),
        )
        .values(
            **changes,
            version=Course.version + 1,
        )
        .returning(Course)
        .execution_options(populate_existing=True)
    )

    return await session.scalar(statement)
