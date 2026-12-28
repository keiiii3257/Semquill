from alembic import context
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from semquill.config import MigrationSettings
from semquill.db.models import Profile


def execute_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Profile.metadata,
        version_table_schema="public",
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    baseline_connection = context.config.attributes.get("baseline_connection")

    # Explicit administrative baseline execution.
    if baseline_connection is not None:
        if not isinstance(baseline_connection, Connection):
            raise RuntimeError("Invalid administrative baseline connection")

        if not baseline_connection.in_transaction():
            raise RuntimeError("Administrative baseline requires an active transaction")

        current_user, session_user = baseline_connection.execute(
            text("SELECT current_user, session_user")
        ).one()

        if current_user != "postgres" or session_user != "postgres":
            raise RuntimeError("Administrative baseline must use postgres")

        if context.get_revision_argument() != "0001":
            raise RuntimeError("Administrative baseline is restricted to revision 0001")

        execute_migrations(baseline_connection)
        return

    # Ordinary migration execution.
    settings = MigrationSettings()

    database_url = make_url(settings.database_migration_url.get_secret_value())

    engine = create_engine(
        database_url,
        poolclass=NullPool,
        hide_parameters=True,
    )

    try:
        with engine.begin() as connection:
            current_user, session_user = connection.execute(
                text("SELECT current_user, session_user")
            ).one()

            if (
                current_user != "semquill_migrator"
                or session_user != "semquill_migrator"
            ):
                raise RuntimeError("Migrations must use the semquill_migrator role")

            execute_migrations(connection)
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("Offline migrations are not currently supported")

run_migrations_online()
