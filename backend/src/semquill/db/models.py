from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    FetchedValue,
    ForeignKeyConstraint,
    PrimaryKeyConstraint,
    Table,
    Text,
    text,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

from semquill.db.base import Base

# External table definition for foreign key metadata only.
auth_users = Table(
    "users",
    Base.metadata,
    Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
    ),
    schema="auth",
    info={"external": True},
)


class Profile(Base):
    __tablename__ = "profiles"

    __table_args__ = (
        PrimaryKeyConstraint(
            "id",
            name="pk_profiles",
        ),
        ForeignKeyConstraint(
            ["id"],
            ["auth.users.id"],
            name="fk_profiles_auth_users",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "jsonb_typeof(preferences) = 'object'",
            name="ck_profiles_preferences_object",
        ),
        CheckConstraint(
            """
            COALESCE(
                preferences->>'default_missing_policy'
                    IN ('zero', 'exclude'),
                false
            )
            """,
            name="ck_profiles_missing_policy",
        ),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(
        postgresql.UUID(as_uuid=True),
        primary_key=True,
    )

    display_name: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    timezone: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'UTC'"),
    )

    preferences: Mapped[dict[str, object]] = mapped_column(
        postgresql.JSONB(),
        nullable=False,
        server_default=text("""'{"default_missing_policy": "zero"}'::jsonb"""),
    )

    ai_consent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
        server_onupdate=FetchedValue(),
    )
