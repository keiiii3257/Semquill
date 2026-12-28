"""Create profiles and row-level security.

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    connection = op.get_bind()

    current_user, session_user = connection.execute(
        sa.text("SELECT current_user, session_user")
    ).one()

    if current_user != "postgres" or session_user != "postgres":
        raise RuntimeError(
            "Revision 0001 requires administrative baseline provisioning"
        )

    # Create the initial application table.
    op.create_table(
        "profiles",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column(
            "display_name",
            sa.Text(),
            nullable=True,
        ),
        sa.Column(
            "timezone",
            sa.Text(),
            server_default=sa.text("'UTC'"),
            nullable=False,
        ),
        sa.Column(
            "preferences",
            postgresql.JSONB(),
            server_default=sa.text("""'{"default_missing_policy": "zero"}'::jsonb"""),
            nullable=False,
        ),
        sa.Column(
            "ai_consent_at",
            sa.DateTime(timezone=True),
            nullable=True,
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
            name="pk_profiles",
        ),
        sa.ForeignKeyConstraint(
            ["id"],
            ["auth.users.id"],
            name="fk_profiles_auth_users",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(preferences) = 'object'",
            name="ck_profiles_preferences_object",
        ),
        sa.CheckConstraint(
            """
            COALESCE(
                preferences->>'default_missing_policy'
                    IN ('zero', 'exclude'),
                false
            )
            """,
            name="ck_profiles_missing_policy",
        ),
        schema="public",
    )

    # Resolve transaction-scoped identity safely.
    op.execute(
        """
        CREATE FUNCTION public.semquill_current_user_id()
        RETURNS uuid
        LANGUAGE sql
        STABLE
        SECURITY INVOKER
        SET search_path = pg_catalog
        AS $$
            SELECT CASE
                WHEN current_setting('app.user_id', true)
                    ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
                THEN current_setting('app.user_id', true)::uuid
                ELSE NULL::uuid
            END
        $$;
        """
    )

    # Reusable updated_at trigger function.
    op.execute(
        """
        CREATE FUNCTION public.semquill_touch_updated_at()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY INVOKER
        SET search_path = pg_catalog
        AS $$
        BEGIN
            NEW.updated_at = now();
            RETURN NEW;
        END;
        $$;
        """
    )

    op.execute(
        """
        CREATE TRIGGER profiles_touch_updated_at
        BEFORE UPDATE ON public.profiles
        FOR EACH ROW
        EXECUTE FUNCTION public.semquill_touch_updated_at();
        """
    )

    # Remove default Supabase and public table privileges.
    op.execute(
        """
        REVOKE ALL PRIVILEGES ON TABLE public.profiles
        FROM PUBLIC, anon, authenticated, service_role;
        """
    )

    # Grant only required runtime operations.
    op.execute(
        """
        GRANT SELECT, INSERT, UPDATE ON TABLE public.profiles
        TO semquill_app;
        """
    )

    # Restrict function execution.
    op.execute(
        """
        REVOKE ALL PRIVILEGES ON FUNCTION
            public.semquill_current_user_id()
        FROM PUBLIC, anon, authenticated, service_role;
        """
    )

    op.execute(
        """
        REVOKE ALL PRIVILEGES ON FUNCTION
            public.semquill_touch_updated_at()
        FROM PUBLIC, anon, authenticated, service_role;
        """
    )

    op.execute(
        """
        GRANT EXECUTE ON FUNCTION
            public.semquill_current_user_id()
        TO semquill_app;
        """
    )

    # Enable and enforce row-level security.
    op.execute(
        """
        ALTER TABLE public.profiles
        ENABLE ROW LEVEL SECURITY;
        """
    )

    op.execute(
        """
        ALTER TABLE public.profiles
        FORCE ROW LEVEL SECURITY;
        """
    )

    # Restrict every row to its authenticated owner.
    op.execute(
        """
        CREATE POLICY profiles_owner
        ON public.profiles
        FOR ALL
        TO semquill_app
        USING (
            id = public.semquill_current_user_id()
        )
        WITH CHECK (
            id = public.semquill_current_user_id()
        );
        """
    )


def downgrade() -> None:
    raise RuntimeError("The administrative baseline cannot be automatically downgraded")
