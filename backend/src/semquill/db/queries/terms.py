from datetime import date, datetime
from typing import TypedDict
from uuid import UUID

from sqlalchemy import select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from semquill.db.models import Course, Term
from semquill.domain.term_pagination import TermCursor


class TermChanges(TypedDict, total=False):
    name: str
    start_date: date
    end_date: date
    timezone: str
    archived_at: datetime | None
    deleted_at: datetime | None


async def create_term(
    session: AsyncSession,
    user_id: UUID,
    *,
    name: str,
    start_date: date,
    end_date: date,
    timezone: str,
) -> Term:
    """Create a term owned by the authenticated user."""
    term = Term(
        user_id=user_id,
        name=name,
        start_date=start_date,
        end_date=end_date,
        timezone=timezone,
    )

    session.add(term)

    await session.flush()
    await session.refresh(term)

    return term


async def get_term(
    session: AsyncSession,
    user_id: UUID,
    term_id: UUID,
    *,
    for_update: bool = False,
) -> Term | None:
    """Retrieve an owned term that has not been deleted."""
    statement = select(Term).where(
        Term.id == term_id,
        Term.user_id == user_id,
        Term.deleted_at.is_(None),
    )

    if for_update:
        statement = statement.with_for_update()

    statement = statement.execution_options(
        populate_existing=True,
    )

    return await session.scalar(statement)


async def term_has_courses(
    session: AsyncSession,
    user_id: UUID,
    term_id: UUID,
) -> bool:
    """Check whether an owned term contains non-deleted courses."""
    statement = (
        select(Course.id)
        .where(
            Course.user_id == user_id,
            Course.term_id == term_id,
            Course.deleted_at.is_(None),
        )
        .limit(1)
    )

    return (await session.scalar(statement)) is not None


async def list_terms(
    session: AsyncSession,
    user_id: UUID,
    *,
    archived: bool = False,
    limit: int = 50,
    cursor: TermCursor | None = None,
) -> list[Term]:
    """Retrieve one page plus a possible lookahead record."""
    if not 1 <= limit <= 200:
        raise ValueError("Term limit must be between 1 and 200")

    if cursor is not None and cursor.archived != archived:
        raise ValueError("Cursor archive filter mismatch")

    statement = select(Term).where(
        Term.user_id == user_id,
        Term.deleted_at.is_(None),
    )

    if archived:
        statement = statement.where(
            Term.archived_at.is_not(None),
        )
    else:
        statement = statement.where(
            Term.archived_at.is_(None),
        )

    if cursor is not None:
        statement = statement.where(
            tuple_(Term.created_at, Term.id) < tuple_(cursor.created_at, cursor.id)
        )

    statement = (
        statement.order_by(
            Term.created_at.desc(),
            Term.id.desc(),
        )
        .limit(limit + 1)
        .execution_options(populate_existing=True)
    )

    return list(await session.scalars(statement))


async def update_term(
    session: AsyncSession,
    user_id: UUID,
    term_id: UUID,
    changes: TermChanges,
) -> Term | None:
    """Persist changes and increment the term version."""
    if not changes:
        return await get_term(
            session,
            user_id,
            term_id,
        )

    statement = (
        update(Term)
        .where(
            Term.id == term_id,
            Term.user_id == user_id,
            Term.deleted_at.is_(None),
        )
        .values(
            **changes,
            version=Term.version + 1,
        )
        .returning(Term)
        .execution_options(populate_existing=True)
    )

    return await session.scalar(statement)
