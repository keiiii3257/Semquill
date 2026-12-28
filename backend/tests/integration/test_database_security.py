import os
import secrets
from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from semquill.config import Settings
from semquill.db.models import Profile
from semquill.db.session import Database

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(
        os.getenv("SEMQUILL_LOCAL_RLS_TEST") != "1",
        reason="Requires an explicitly enabled local database",
    ),
]


@pytest.fixture
def local_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> Settings:
    settings = Settings()

    if settings.app_env not in {"development", "test"}:
        pytest.fail(
            "Database security tests require a local environment",
            pytrace=False,
        )

    if str(settings.supabase_url).rstrip("/") != ("http://127.0.0.1:54321"):
        pytest.fail(
            "Database security tests cannot use hosted Supabase",
            pytrace=False,
        )

    url = make_url(settings.database_url.get_secret_value())

    if (
        url.host
        not in {
            "127.0.0.1",
            "localhost",
            "host.docker.internal",
        }
        or url.port != 54322
        or url.database != "postgres"
        or url.username != "semquill_app"
    ):
        pytest.fail(
            "Unexpected local database configuration",
            pytrace=False,
        )

    # Tests run directly from the developer's machine.
    local_url = url.set(host="127.0.0.1")

    monkeypatch.setenv(
        "DATABASE_URL",
        local_url.render_as_string(hide_password=False),
    )

    return Settings()


@pytest.fixture
async def database(
    local_settings: Settings,
) -> AsyncIterator[Database]:
    db = Database(local_settings, pool_size=1)

    try:
        yield db
    finally:
        await db.close()


@pytest.fixture
async def raw_engine(
    local_settings: Settings,
) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(
        make_url(local_settings.database_url.get_secret_value()),
        pool_size=1,
        max_overflow=0,
        pool_reset_on_return="rollback",
        hide_parameters=True,
        connect_args={
            "prepare_threshold": None,
        },
    )

    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def users(
    local_settings: Settings,
) -> AsyncIterator[tuple[UUID, UUID]]:
    service_role_key = os.getenv(
        "SEMQUILL_LOCAL_SERVICE_ROLE_KEY",
        "",
    )

    if not service_role_key:
        pytest.fail(
            "Local Auth service-role key is required",
            pytrace=False,
        )

    auth_url = "http://127.0.0.1:54321/auth/v1"
    created_ids: list[UUID] = []

    async with httpx.AsyncClient(
        headers={
            "apikey": service_role_key,
            "Authorization": f"Bearer {service_role_key}",
        },
        timeout=10,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        try:
            for _ in range(2):
                response = await client.post(
                    f"{auth_url}/admin/users",
                    json={
                        "email": (f"semquill-rls-{uuid4().hex}@example.com"),
                        "password": secrets.token_urlsafe(24),
                        "email_confirm": True,
                    },
                )

                if not response.is_success:
                    pytest.fail(
                        f"Local Auth user creation failed: HTTP {response.status_code}",
                        pytrace=False,
                    )

                created_ids.append(UUID(response.json()["id"]))

            yield created_ids[0], created_ids[1]

        finally:
            cleanup_failures: list[int] = []

            for user_id in created_ids:
                response = await client.delete(f"{auth_url}/admin/users/{user_id}")

                if not response.is_success:
                    cleanup_failures.append(response.status_code)

            if cleanup_failures:
                pytest.fail(
                    f"Synthetic Auth user cleanup failed: {cleanup_failures}",
                    pytrace=False,
                )


@pytest.fixture
async def profiles(
    database: Database,
    users: tuple[UUID, UUID],
) -> tuple[UUID, UUID]:
    user_a, user_b = users

    for user_id, display_name in (
        (user_a, "User A"),
        (user_b, "User B"),
    ):
        async with database.user_transaction(user_id) as session:
            session.add(
                Profile(
                    id=user_id,
                    display_name=display_name,
                )
            )

    return user_a, user_b


async def test_unfiltered_profile_reads(
    database: Database,
    profiles: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles

    async with database.user_transaction(user_a) as session:
        pid_a = await session.scalar(text("SELECT pg_backend_pid()"))

        visible_ids = (await session.scalars(select(Profile.id))).all()

        assert visible_ids == [user_a]

    assert await database.is_ready()

    async with database.user_transaction(user_b) as session:
        pid_b = await session.scalar(text("SELECT pg_backend_pid()"))

        visible_ids = (await session.scalars(select(Profile.id))).all()

        assert visible_ids == [user_b]

    # Verify that both transactions used the same connection.
    assert pid_a == pid_b

    assert await database.is_ready()


async def test_cross_user_profile_read(
    database: Database,
    profiles: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles

    async with database.user_transaction(user_a) as session:
        own_profile = await session.get(
            Profile,
            user_a,
        )

        other_profile = await session.get(
            Profile,
            user_b,
        )

        assert own_profile is not None
        assert own_profile.id == user_a
        assert other_profile is None


async def test_cross_user_profile_update(
    database: Database,
    profiles: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles

    async with database.user_transaction(user_a) as session:
        result = await session.execute(
            update(Profile)
            .where(Profile.id == user_b)
            .values(display_name="Unauthorized update")
            .returning(Profile.id)
        )

        assert result.scalar_one_or_none() is None

    async with database.user_transaction(user_b) as session:
        profile = await session.get(
            Profile,
            user_b,
        )

        assert profile is not None
        assert profile.display_name == "User B"


async def test_cross_user_profile_insert(
    database: Database,
    users: tuple[UUID, UUID],
) -> None:
    user_a, user_b = users

    with pytest.raises(DBAPIError) as error:
        async with database.user_transaction(user_a) as session:
            session.add(
                Profile(
                    id=user_b,
                    display_name="Unauthorized profile",
                )
            )

            await session.flush()

    assert (
        getattr(
            error.value.orig,
            "sqlstate",
            None,
        )
        == "42501"
    )

    # Verify that the failed transaction did not poison the pool.
    assert await database.is_ready()

    # User B must still be able to create their own profile.
    async with database.user_transaction(user_b) as session:
        session.add(
            Profile(
                id=user_b,
                display_name="User B",
            )
        )

        await session.flush()

    async with database.user_transaction(user_b) as session:
        profile = await session.get(
            Profile,
            user_b,
        )

        assert profile is not None
        assert profile.display_name == "User B"


@pytest.mark.parametrize(
    "identity",
    [
        None,
        "",
        "not-a-valid-uuid",
    ],
    ids=["missing", "empty", "malformed"],
)
async def test_invalid_identity_fails_closed(
    raw_engine: AsyncEngine,
    profiles: tuple[UUID, UUID],
    identity: str | None,
) -> None:
    user_a, _ = profiles

    async with raw_engine.begin() as connection:
        if identity is not None:
            await connection.execute(
                text(
                    """
                    SELECT set_config(
                        'app.user_id',
                        :identity,
                        true
                    )
                    """
                ),
                {"identity": identity},
            )

        resolved_identity = await connection.scalar(
            text("SELECT public.semquill_current_user_id()")
        )

        assert resolved_identity is None

        visible_ids = (await connection.scalars(select(Profile.id))).all()

        assert visible_ids == []

    # Verify that writes are also rejected.
    with pytest.raises(DBAPIError) as error:
        async with raw_engine.begin() as connection:
            if identity is not None:
                await connection.execute(
                    text(
                        """
                        SELECT set_config(
                            'app.user_id',
                            :identity,
                            true
                        )
                        """
                    ),
                    {"identity": identity},
                )

            await connection.execute(
                insert(Profile).values(
                    id=user_a,
                    display_name="Unauthorized profile",
                )
            )

    assert (
        getattr(
            error.value.orig,
            "sqlstate",
            None,
        )
        == "42501"
    )


@pytest.mark.parametrize(
    "rollback",
    [False, True],
    ids=["commit", "rollback"],
)
async def test_pooled_identity_is_cleared(
    raw_engine: AsyncEngine,
    profiles: tuple[UUID, UUID],
    rollback: bool,
) -> None:
    user_a, _ = profiles

    async with raw_engine.begin() as connection:
        first_pid = await connection.scalar(text("SELECT pg_backend_pid()"))

        await connection.execute(
            text(
                """
                SELECT set_config(
                    'app.user_id',
                    :user_id,
                    true
                )
                """
            ),
            {"user_id": str(user_a)},
        )

        visible_ids = (await connection.scalars(select(Profile.id))).all()

        assert visible_ids == [user_a]

        if rollback:
            await connection.rollback()

    async with raw_engine.begin() as connection:
        second_pid = await connection.scalar(text("SELECT pg_backend_pid()"))

        # Verify that the same physical connection was reused.
        assert first_pid == second_pid

        resolved_identity = await connection.scalar(
            text("SELECT public.semquill_current_user_id()")
        )

        assert resolved_identity is None

        visible_ids = (await connection.scalars(select(Profile.id))).all()

        assert visible_ids == []


async def test_failed_transaction_rolls_back_changes(
    database: Database,
    profiles: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles

    with pytest.raises(
        RuntimeError,
        match="Simulated application failure",
    ):
        async with database.user_transaction(user_a) as session:
            await session.execute(
                update(Profile)
                .where(Profile.id == user_a)
                .values(display_name="Temporary change")
            )

            raise RuntimeError("Simulated application failure")

    assert await database.is_ready()

    async with database.user_transaction(user_a) as session:
        profile = await session.get(
            Profile,
            user_a,
        )

        assert profile is not None
        assert profile.display_name == "User A"

    async with database.user_transaction(user_b) as session:
        visible_ids = (await session.scalars(select(Profile.id))).all()

        assert visible_ids == [user_b]


@pytest.mark.parametrize(
    "statement",
    [
        "SET LOCAL ROLE semquill_migrator",
        "SELECT version_num FROM public.alembic_version",
        "SELECT id FROM auth.users LIMIT 0",
        "CREATE TABLE public.semquill_ddl_probe (id integer)",
        "DELETE FROM public.profiles WHERE false",
    ],
    ids=[
        "privileged-role",
        "migration-history",
        "auth-schema",
        "schema-modification",
        "profile-deletion",
    ],
)
async def test_runtime_privilege_denied(
    raw_engine: AsyncEngine,
    statement: str,
) -> None:
    with pytest.raises(DBAPIError) as error:
        async with raw_engine.begin() as connection:
            await connection.execute(text(statement))

            pytest.fail("Restricted database operation was allowed")

    assert (
        getattr(
            error.value.orig,
            "sqlstate",
            None,
        )
        == "42501"
    )


async def test_runtime_role_security_attributes(
    raw_engine: AsyncEngine,
) -> None:
    async with raw_engine.begin() as connection:
        valid_role = await connection.scalar(
            text(
                """
                SELECT
                    current_user = 'semquill_app'
                    AND NOT rolsuper
                    AND NOT rolbypassrls
                    AND NOT rolcreatedb
                    AND NOT rolcreaterole
                    AND NOT rolreplication
                    AND NOT has_schema_privilege(
                        current_user,
                        'public',
                        'CREATE'
                    )
                    AND NOT pg_has_role(
                        current_user,
                        'semquill_migrator',
                        'SET'
                    )
                    AND row_security_active(
                        'public.profiles'
                    )
                FROM pg_catalog.pg_roles
                WHERE rolname = current_user
                """
            )
        )

        assert valid_role is True


async def test_profile_requires_existing_auth_user(
    database: Database,
) -> None:
    nonexistent_user = uuid4()

    with pytest.raises(DBAPIError) as error:
        async with database.user_transaction(nonexistent_user) as session:
            session.add(
                Profile(
                    id=nonexistent_user,
                    display_name="Nonexistent auth user",
                )
            )

            await session.flush()

    assert (
        getattr(
            error.value.orig,
            "sqlstate",
            None,
        )
        == "23503"
    )


@pytest.fixture
async def pooler_engine(
    local_settings: Settings,
) -> AsyncIterator[AsyncEngine]:
    url = make_url(local_settings.database_url.get_secret_value()).set(
        host="127.0.0.1",
        port=54329,
        username="semquill_app.pooler-dev",
    )

    engine = create_async_engine(
        url,
        poolclass=NullPool,
        hide_parameters=True,
        connect_args={
            "prepare_threshold": None,
            "connect_timeout": 5,
        },
    )

    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.mark.skipif(
    os.getenv("SEMQUILL_LOCAL_POOLER_TEST") != "1",
    reason="Requires the local transaction pooler",
)
@pytest.mark.parametrize(
    "rollback",
    [False, True],
    ids=["commit", "rollback"],
)
async def test_transaction_pooler_identity_isolation(
    pooler_engine: AsyncEngine,
    profiles: tuple[UUID, UUID],
    rollback: bool,
) -> None:
    user_a, user_b = profiles

    async with pooler_engine.begin() as connection:
        first_pid = await connection.scalar(text("SELECT pg_backend_pid()"))

        await connection.execute(
            text(
                """
                SELECT set_config(
                    'app.user_id',
                    :user_id,
                    true
                )
                """
            ),
            {"user_id": str(user_a)},
        )

        visible_ids = (await connection.scalars(select(Profile.id))).all()

        assert visible_ids == [user_a]

        if rollback:
            await connection.rollback()

    async with pooler_engine.begin() as connection:
        second_pid = await connection.scalar(text("SELECT pg_backend_pid()"))

        assert first_pid == second_pid

        # A new pooler client must not inherit User A's identity.
        previous_identity = await connection.scalar(
            text("SELECT public.semquill_current_user_id()")
        )

        assert previous_identity is None

        visible_ids = (await connection.scalars(select(Profile.id))).all()

        assert visible_ids == []

        # Establish User B's identity.
        await connection.execute(
            text(
                """
                SELECT set_config(
                    'app.user_id',
                    :user_id,
                    true
                )
                """
            ),
            {"user_id": str(user_b)},
        )

        visible_ids = (await connection.scalars(select(Profile.id))).all()

        assert visible_ids == [user_b]


async def test_data_api_roles_cannot_access_profiles(
    raw_engine: AsyncEngine,
) -> None:
    async with raw_engine.begin() as connection:
        restricted_access = await connection.scalar(
            text(
                """
                SELECT NOT EXISTS (
                    SELECT 1
                    FROM unnest(
                        ARRAY[
                            'anon',
                            'authenticated',
                            'service_role'
                        ]
                    ) AS roles(role_name)
                    CROSS JOIN unnest(
                        ARRAY[
                            'SELECT',
                            'INSERT',
                            'UPDATE',
                            'DELETE',
                            'TRUNCATE',
                            'REFERENCES',
                            'TRIGGER'
                        ]
                    ) AS privileges(privilege)
                    WHERE has_table_privilege(
                        role_name::name,
                        'public.profiles',
                        privilege
                    )
                )
                """
            )
        )

        assert restricted_access is True
