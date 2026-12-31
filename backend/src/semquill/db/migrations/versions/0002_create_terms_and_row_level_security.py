"""Create terms and row-level security.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "terms",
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
            "name",
            sa.Text(),
            nullable=False,
        ),
        sa.Column(
            "start_date",
            sa.Date(),
            nullable=False,
        ),
        sa.Column(
            "end_date",
            sa.Date(),
            nullable=False,
        ),
        sa.Column(
            "timezone",
            sa.Text(),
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
            name="pk_terms",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["public.profiles.id"],
            name="fk_terms_profiles",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "id",
            "user_id",
            name="uq_terms_id_user_id",
        ),
        sa.CheckConstraint(
            "end_date > start_date",
            name="ck_terms_date_range",
        ),
        sa.CheckConstraint(
            "version >= 1",
            name="ck_terms_version",
        ),
        sa.CheckConstraint(
            "char_length(btrim(name)) BETWEEN 1 AND 100",
            name="ck_terms_name_length",
        ),
        sa.CheckConstraint(
            "char_length(timezone) BETWEEN 1 AND 255",
            name="ck_terms_timezone_length",
        ),
        schema="public",
    )

    # Support owner-filtered lists and cursor pagination.
    op.create_index(
        "ix_terms_user_created_id",
        "terms",
        ["user_id", "created_at", "id"],
        schema="public",
    )

    # Reuse the existing updated_at trigger function.
    op.execute(
        """
        CREATE TRIGGER terms_touch_updated_at
        BEFORE UPDATE ON public.terms
        FOR EACH ROW
        EXECUTE FUNCTION public.semquill_touch_updated_at();
        """
    )

    # Remove default privileges before granting runtime access.
    op.execute(
        """
        REVOKE ALL PRIVILEGES ON TABLE public.terms
        FROM PUBLIC, anon, authenticated,
             service_role, semquill_app;
        """
    )

    op.execute(
        """
        GRANT SELECT, INSERT, UPDATE
        ON TABLE public.terms
        TO semquill_app;
        """
    )

    # Enforce row-level ownership.
    op.execute(
        """
        ALTER TABLE public.terms
        ENABLE ROW LEVEL SECURITY;
        """
    )

    op.execute(
        """
        ALTER TABLE public.terms
        FORCE ROW LEVEL SECURITY;
        """
    )

    op.execute(
        """
        CREATE POLICY terms_owner
        ON public.terms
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
        "terms",
        schema="public",
    )
