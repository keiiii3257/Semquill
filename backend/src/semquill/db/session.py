from asyncio import timeout
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from semquill.config import Settings


class Database:
    """Manage runtime database connections and user transactions."""

    def __init__(
        self,
        settings: Settings,
        *,
        pool_size: int = 5,
    ) -> None:
        url = make_url(settings.database_url.get_secret_value())

        self._engine = create_async_engine(
            url,
            isolation_level="READ COMMITTED",
            pool_size=pool_size,
            max_overflow=0,
            pool_timeout=5,
            pool_pre_ping=True,
            pool_reset_on_return="rollback",
            hide_parameters=True,
            connect_args={
                "prepare_threshold": None,
                "connect_timeout": 5,
            },
        )

        self._sessions = async_sessionmaker(
            bind=self._engine,
            expire_on_commit=False,
            autobegin=False,
        )

    @asynccontextmanager
    async def user_transaction(
        self,
        user_id: UUID | None,
    ) -> AsyncIterator[AsyncSession]:
        """Open a transaction with a verified user's identity."""

        if not isinstance(user_id, UUID):
            raise ValueError("An authenticated user UUID is required")

        async with self._sessions.begin() as session:
            # Establish identity before any user-data queries.
            identity = await session.scalar(
                text(
                    """
                    SELECT pg_catalog.set_config(
                        'app.user_id',
                        :user_id,
                        true
                    )
                    """
                ),
                {"user_id": str(user_id)},
            )

            if identity != str(user_id):
                raise RuntimeError("Failed to establish database user identity")

            # Verify the actual database role and its privileges.
            valid_role = await session.scalar(
                text(
                    """
                    SELECT
                        current_user = 'semquill_app'
                        AND session_user = 'semquill_app'
                        AND NOT rolsuper
                        AND NOT rolbypassrls
                    FROM pg_catalog.pg_roles
                    WHERE rolname = current_user
                    """
                )
            )

            if valid_role is not True:
                raise RuntimeError("Database connection uses an unauthorized role")

            yield session

    async def is_ready(self) -> bool:
        """Check database availability without accessing user data."""

        try:
            async with timeout(3):
                async with self._engine.connect() as connection:
                    valid_role = await connection.scalar(
                        text(
                            """
                            SELECT
                                current_user = 'semquill_app'
                                AND session_user = 'semquill_app'
                                AND NOT rolsuper
                                AND NOT rolbypassrls
                                AND NULLIF(
                                    current_setting('app.user_id', true),
                                    ''
                                ) IS NULL
                            FROM pg_catalog.pg_roles
                            WHERE rolname = current_user
                            """
                        )
                    )

                    return valid_role is True

        except (SQLAlchemyError, TimeoutError):
            return False

    async def close(self) -> None:
        """Dispose of the connection pool."""

        await self._engine.dispose()
