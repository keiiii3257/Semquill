from typing import TypedDict
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from semquill.db.models import Profile


class ProfileChanges(TypedDict, total=False):
    display_name: str | None
    timezone: str
    preferences: dict[str, object]


async def get_profile(
    session: AsyncSession,
    user_id: UUID,
    *,
    for_update: bool = False,
) -> Profile | None:
    """Retrieve the authenticated user's profile."""
    statement = select(Profile).where(
        Profile.id == user_id,
    )

    if for_update:
        statement = statement.with_for_update()

    statement = statement.execution_options(
        populate_existing=True,
    )

    return await session.scalar(statement)


async def get_or_create_profile(
    session: AsyncSession,
    user_id: UUID,
    *,
    for_update: bool = False,
) -> Profile:
    """Retrieve or initialize a profile without duplicate creation."""
    profile = await get_profile(
        session,
        user_id,
        for_update=for_update,
    )

    if profile is not None:
        return profile

    statement = (
        insert(Profile)
        .values(id=user_id)
        .on_conflict_do_nothing(
            index_elements=[Profile.id],
        )
    )

    await session.execute(statement)

    profile = await get_profile(
        session,
        user_id,
        for_update=for_update,
    )

    if profile is None:
        raise RuntimeError("Profile initialization did not produce a visible profile")

    return profile


async def update_profile(
    session: AsyncSession,
    user_id: UUID,
    changes: ProfileChanges,
) -> Profile | None:
    """Persist explicitly supplied profile changes."""
    if not changes:
        return await get_profile(session, user_id)

    statement = (
        update(Profile)
        .where(Profile.id == user_id)
        .values(**changes)
        .returning(Profile)
        .execution_options(populate_existing=True)
    )

    return await session.scalar(statement)
