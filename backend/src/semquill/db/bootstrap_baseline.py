import os
from getpass import getpass

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

BASELINE_REVISION = "0001"


def verify_uninitialized(connection: Connection) -> None:
    existing_objects = connection.execute(
        text(
            """
            SELECT
                to_regclass('public.profiles') IS NOT NULL
                OR to_regclass('public.alembic_version') IS NOT NULL
                OR to_regprocedure(
                    'public.semquill_current_user_id()'
                ) IS NOT NULL
                OR to_regprocedure(
                    'public.semquill_touch_updated_at()'
                ) IS NOT NULL
            """
        )
    ).scalar_one()

    if existing_objects:
        raise RuntimeError(
            "Application database is already initialized "
            "or contains unexpected baseline objects"
        )


def apply_baseline(connection: Connection) -> None:
    current_user, session_user = connection.execute(
        text("SELECT current_user, session_user")
    ).one()

    if current_user != "postgres" or session_user != "postgres":
        raise RuntimeError("Administrative baseline requires the postgres role")

    # Prevent concurrent attempts to provision the database.
    connection.execute(text("SELECT pg_advisory_xact_lock(817264001)"))

    verify_uninitialized(connection)

    # Preserve original role memberships.
    membership_query = text(
        """
        SELECT
            grantor,
            admin_option,
            inherit_option,
            set_option
        FROM pg_auth_members
        WHERE roleid = 'semquill_migrator'::regrole
            AND member = 'postgres'::regrole
        ORDER BY grantor
        """
    )

    original_memberships = connection.execute(membership_query).all()

    existing_self_grant = connection.execute(
        text(
            """
            SELECT EXISTS (
                SELECT 1
                FROM pg_auth_members
                WHERE roleid = 'semquill_migrator'::regrole
                    AND member = 'postgres'::regrole
                    AND grantor = 'postgres'::regrole
            )
            """
        )
    ).scalar_one()

    if existing_self_grant:
        raise RuntimeError("Unexpected existing administrative role membership")

    # Temporarily permit ownership transfer.
    connection.execute(
        text(
            """
            GRANT semquill_migrator TO postgres
            WITH SET TRUE
            GRANTED BY postgres
            """
        )
    )

    # Apply exactly the initial Alembic revision.
    config = Config("alembic.ini")
    config.attributes["baseline_connection"] = connection

    command.upgrade(config, BASELINE_REVISION)

    # Verify Alembic recorded the expected revision.
    recorded_revision = connection.execute(
        text(
            """
            SELECT version_num
            FROM public.alembic_version
            """
        )
    ).scalar_one()

    if recorded_revision != BASELINE_REVISION:
        raise RuntimeError("Unexpected Alembic baseline revision")

    # Protect internal migration history.
    connection.execute(
        text(
            """
            REVOKE ALL PRIVILEGES
            ON TABLE public.alembic_version
            FROM PUBLIC, anon, authenticated,
                service_role, semquill_app
            """
        )
    )

    # Transfer application object ownership.
    connection.execute(
        text(
            """
            ALTER TABLE public.profiles
            OWNER TO semquill_migrator
            """
        )
    )

    connection.execute(
        text(
            """
            ALTER FUNCTION public.semquill_current_user_id()
            OWNER TO semquill_migrator
            """
        )
    )

    connection.execute(
        text(
            """
            ALTER FUNCTION public.semquill_touch_updated_at()
            OWNER TO semquill_migrator
            """
        )
    )

    connection.execute(
        text(
            """
            ALTER TABLE public.alembic_version
            OWNER TO semquill_migrator
            """
        )
    )

    # Remove only the temporary membership granted by postgres.
    connection.execute(
        text(
            """
            REVOKE semquill_migrator FROM postgres
            GRANTED BY postgres
            """
        )
    )

    restored_memberships = connection.execute(membership_query).all()

    if restored_memberships != original_memberships:
        raise RuntimeError("Administrative role memberships were not restored")


def main() -> None:
    password = os.getenv("SEMQUILL_BOOTSTRAP_PASSWORD") or getpass(
        "Local Supabase postgres password: "
    )

    if not password:
        raise RuntimeError("Administrative password is required")

    # This provisioning runner is intentionally local-only.
    url = URL.create(
        drivername="postgresql+psycopg",
        username="postgres",
        password=password,
        host="127.0.0.1",
        port=54322,
        database="postgres",
        query={"sslmode": "disable"},
    )

    engine = create_engine(
        url,
        poolclass=NullPool,
        hide_parameters=True,
    )

    try:
        with engine.begin() as connection:
            apply_baseline(connection)
    finally:
        engine.dispose()

    print("Administrative baseline 0001 applied successfully.")


if __name__ == "__main__":
    main()
