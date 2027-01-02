from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    FetchedValue,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    Table,
    Text,
    UniqueConstraint,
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


class Term(Base):
    __tablename__ = "terms"

    __table_args__ = (
        PrimaryKeyConstraint(
            "id",
            name="pk_terms",
        ),
        ForeignKeyConstraint(
            ["user_id"],
            ["public.profiles.id"],
            name="fk_terms_profiles",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "id",
            "user_id",
            name="uq_terms_id_user_id",
        ),
        CheckConstraint(
            "end_date > start_date",
            name="ck_terms_date_range",
        ),
        CheckConstraint(
            "version >= 1",
            name="ck_terms_version",
        ),
        CheckConstraint(
            "char_length(btrim(name)) BETWEEN 1 AND 100",
            name="ck_terms_name_length",
        ),
        CheckConstraint(
            "char_length(timezone) BETWEEN 1 AND 255",
            name="ck_terms_timezone_length",
        ),
        Index(
            "ix_terms_user_created_id",
            "user_id",
            "created_at",
            "id",
        ),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=text("pg_catalog.gen_random_uuid()"),
    )

    user_id: Mapped[UUID] = mapped_column(
        postgresql.UUID(as_uuid=True),
        nullable=False,
    )

    name: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    start_date: Mapped[date] = mapped_column(
        Date,
        nullable=False,
    )

    end_date: Mapped[date] = mapped_column(
        Date,
        nullable=False,
    )

    timezone: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("1"),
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


class Course(Base):
    __tablename__ = "courses"

    __table_args__ = (
        PrimaryKeyConstraint(
            "id",
            name="pk_courses",
        ),
        ForeignKeyConstraint(
            ["term_id", "user_id"],
            ["public.terms.id", "public.terms.user_id"],
            name="fk_courses_terms",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id",
            "user_id",
            name="uq_courses_id_user_id",
        ),
        CheckConstraint(
            "char_length(btrim(code)) BETWEEN 1 AND 30",
            name="ck_courses_code_length",
        ),
        CheckConstraint(
            "code = btrim(code)",
            name="ck_courses_code_trimmed",
        ),
        CheckConstraint(
            "char_length(btrim(title)) BETWEEN 1 AND 200",
            name="ck_courses_title_length",
        ),
        CheckConstraint(
            """
            instructor IS NULL
            OR char_length(btrim(instructor)) BETWEEN 1 AND 100
            """,
            name="ck_courses_instructor_length",
        ),
        CheckConstraint(
            "color ~ '^#[0-9A-Fa-f]{6}$'",
            name="ck_courses_color_format",
        ),
        CheckConstraint(
            "credit_hours IS NULL OR credit_hours BETWEEN 0 AND 99.9",
            name="ck_courses_credit_hours",
        ),
        CheckConstraint(
            "missing_policy IN ('inherit', 'zero', 'exclude')",
            name="ck_courses_missing_policy",
        ),
        CheckConstraint(
            "version >= 1",
            name="ck_courses_version",
        ),
        Index(
            "uq_courses_user_term_code",
            "user_id",
            "term_id",
            text("lower(code)"),
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_courses_user_created_id",
            "user_id",
            "created_at",
            "id",
        ),
        Index(
            "ix_courses_user_term_created_id",
            "user_id",
            "term_id",
            "created_at",
            "id",
        ),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=text("pg_catalog.gen_random_uuid()"),
    )

    user_id: Mapped[UUID] = mapped_column(
        postgresql.UUID(as_uuid=True),
        nullable=False,
    )

    term_id: Mapped[UUID] = mapped_column(
        postgresql.UUID(as_uuid=True),
        nullable=False,
    )

    code: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    title: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    instructor: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    color: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'#64748B'"),
    )

    credit_hours: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=3, scale=1),
        nullable=True,
    )

    missing_policy: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("'inherit'"),
    )

    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("1"),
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
