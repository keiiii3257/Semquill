"""Create courses and row-level security.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "courses",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("pg_catalog.gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column(
            "term_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column(
            "code",
            sa.Text(),
            nullable=False,
        ),
        sa.Column(
            "title",
            sa.Text(),
            nullable=False,
        ),
        sa.Column(
            "instructor",
            sa.Text(),
            nullable=True,
        ),
        sa.Column(
            "color",
            sa.Text(),
            server_default=sa.text("'#64748B'"),
            nullable=False,
        ),
        sa.Column(
            "credit_hours",
            sa.Numeric(precision=3, scale=1),
            nullable=True,
        ),
        sa.Column(
            "missing_policy",
            sa.Text(),
            server_default=sa.text("'inherit'"),
            nullable=False,
        ),
        sa.Column(
            "archived_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "deleted_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "version",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint(
            "id",
            name="pk_courses",
        ),
        sa.ForeignKeyConstraint(
            ["term_id", "user_id"],
            ["public.terms.id", "public.terms.user_id"],
            name="fk_courses_terms",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "id",
            "user_id",
            name="uq_courses_id_user_id",
        ),
        sa.CheckConstraint(
            "char_length(btrim(code)) BETWEEN 1 AND 30",
            name="ck_courses_code_length",
        ),
        sa.CheckConstraint(
            "code = btrim(code)",
            name="ck_courses_code_trimmed",
        ),
        sa.CheckConstraint(
            "char_length(btrim(title)) BETWEEN 1 AND 200",
            name="ck_courses_title_length",
        ),
        sa.CheckConstraint(
            """
            instructor IS NULL
            OR char_length(btrim(instructor)) BETWEEN 1 AND 100
            """,
            name="ck_courses_instructor_length",
        ),
        sa.CheckConstraint(
            "color ~ '^#[0-9A-Fa-f]{6}$'",
            name="ck_courses_color_format",
        ),
        sa.CheckConstraint(
            "credit_hours IS NULL OR credit_hours BETWEEN 0 AND 99.9",
            name="ck_courses_credit_hours",
        ),
        sa.CheckConstraint(
            "missing_policy IN ('inherit', 'zero', 'exclude')",
            name="ck_courses_missing_policy",
        ),
        sa.CheckConstraint(
            "version >= 1",
            name="ck_courses_version",
        ),
        schema="public",
    )

    # Prevent duplicate course codes within a term.
    # Archived courses continue to reserve their codes.
    op.create_index(
        "uq_courses_user_term_code",
        "courses",
        ["user_id", "term_id", sa.text("lower(code)")],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
        schema="public",
    )

    # Support owner-filtered lists and cursor pagination.
    op.create_index(
        "ix_courses_user_created_id",
        "courses",
        ["user_id", "created_at", "id"],
        schema="public",
    )

    # Support term-filtered lists and parent-reference checks.
    op.create_index(
        "ix_courses_user_term_created_id",
        "courses",
        ["user_id", "term_id", "created_at", "id"],
        schema="public",
    )

    # Reuse the existing updated_at trigger function.
    op.execute(
        """
        CREATE TRIGGER courses_touch_updated_at
        BEFORE UPDATE ON public.courses
        FOR EACH ROW
        EXECUTE FUNCTION public.semquill_touch_updated_at();
        """
    )

    # Remove default privileges before granting runtime access.
    op.execute(
        """
        REVOKE ALL PRIVILEGES ON TABLE public.courses
        FROM PUBLIC, anon, authenticated,
             service_role, semquill_app;
        """
    )

    op.execute(
        """
        GRANT SELECT, INSERT, UPDATE
        ON TABLE public.courses
        TO semquill_app;
        """
    )

    # Enforce row-level ownership.
    op.execute(
        """
        ALTER TABLE public.courses
        ENABLE ROW LEVEL SECURITY;
        """
    )

    op.execute(
        """
        ALTER TABLE public.courses
        FORCE ROW LEVEL SECURITY;
        """
    )

    op.execute(
        """
        CREATE POLICY courses_owner
        ON public.courses
        FOR ALL
        TO semquill_app
        USING (
            user_id = public.semquill_current_user_id()
        )
        WITH CHECK (
            user_id = public.semquill_current_user_id()
        );
        """
    )


def downgrade() -> None:
    op.drop_table(
        "courses",
        schema="public",
    )
