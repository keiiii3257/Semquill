import os
import secrets
from asyncio import Barrier, TaskGroup
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from sqlalchemy import insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from semquill.api.main import create_app
from semquill.application.profile_service import ProfileService
from semquill.config import Settings
from semquill.db.models import Profile
from semquill.db.queries.profiles import (
    get_or_create_profile,
    get_profile,
    update_profile,
)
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


@dataclass(frozen=True, slots=True)
class LocalAuthAccount:
    id: UUID
    email: str
    password: str = field(repr=False)


@pytest.fixture
async def local_accounts(
    local_settings: Settings,
) -> AsyncIterator[tuple[LocalAuthAccount, LocalAuthAccount]]:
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

    accounts: list[LocalAuthAccount] = []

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
                email = f"semquill-rls-{uuid4().hex}@example.com"
                password = secrets.token_urlsafe(24)

                response = await client.post(
                    f"{auth_url}/admin/users",
                    json={
                        "email": email,
                        "password": password,
                        "email_confirm": True,
                    },
                )

                if not response.is_success:
                    pytest.fail(
                        f"Local Auth user creation failed: HTTP {response.status_code}",
                        pytrace=False,
                    )

                accounts.append(
                    LocalAuthAccount(
                        id=UUID(response.json()["id"]),
                        email=email,
                        password=password,
                    )
                )

            yield accounts[0], accounts[1]

        finally:
            cleanup_failures: list[int] = []

            for account in accounts:
                response = await client.delete(f"{auth_url}/admin/users/{account.id}")

                if not response.is_success:
                    cleanup_failures.append(
                        response.status_code,
                    )

            if cleanup_failures:
                pytest.fail(
                    f"Synthetic Auth user cleanup failed: {cleanup_failures}",
                    pytrace=False,
                )


@pytest.fixture
def users(
    local_accounts: tuple[
        LocalAuthAccount,
        LocalAuthAccount,
    ],
) -> tuple[UUID, UUID]:
    return (
        local_accounts[0].id,
        local_accounts[1].id,
    )


@pytest.fixture
async def live_profile_tokens(
    local_accounts: tuple[
        LocalAuthAccount,
        LocalAuthAccount,
    ],
) -> tuple[str, str]:
    publishable_key = os.getenv(
        "SEMQUILL_LOCAL_PUBLISHABLE_KEY",
        "",
    )

    if not publishable_key.startswith("sb_publishable_"):
        pytest.fail(
            "A local Supabase publishable key is required",
            pytrace=False,
        )

    tokens: list[str] = []

    async with httpx.AsyncClient(
        timeout=10,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        for account in local_accounts:
            response = await client.post(
                "http://127.0.0.1:54321/auth/v1/token",
                params={"grant_type": "password"},
                headers={"apikey": publishable_key},
                json={
                    "email": account.email,
                    "password": account.password,
                },
            )

            if not response.is_success:
                pytest.fail(
                    f"Local Auth sign-in failed: HTTP {response.status_code}",
                    pytrace=False,
                )

            session = response.json()

            token = session.get("access_token")

            if not isinstance(token, str):
                pytest.fail(
                    "Supabase did not issue an access token",
                    pytrace=False,
                )

            assert session["user"]["id"] == str(account.id)

            assert jwt.get_unverified_header(token)["alg"] == ("ES256")

            tokens.append(token)

    return tokens[0], tokens[1]


@pytest.fixture
async def live_profile_client(
    local_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[httpx.AsyncClient]:
    # These tests run directly on the host.
    monkeypatch.setenv(
        "SUPABASE_JWKS_URL",
        "http://127.0.0.1:54321/auth/v1/.well-known/jwks.json",
    )

    settings = Settings()

    app = create_app(settings)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        yield client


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


async def test_profile_queries_initialize_profile(
    database: Database,
    users: tuple[UUID, UUID],
) -> None:
    user_id, _ = users

    async with database.user_transaction(user_id) as session:
        assert await get_profile(session, user_id) is None

        profile = await get_or_create_profile(
            session,
            user_id,
        )

        assert profile.id == user_id
        assert profile.display_name is None
        assert profile.timezone == "UTC"
        assert profile.preferences == {
            "default_missing_policy": "zero",
        }
        assert profile.ai_consent_at is None
        assert profile.created_at is not None
        assert profile.updated_at is not None


async def test_profile_queries_repeated_initialization(
    database: Database,
    users: tuple[UUID, UUID],
) -> None:
    user_id, _ = users

    async with database.user_transaction(user_id) as session:
        first = await get_or_create_profile(
            session,
            user_id,
        )

        created_at = first.created_at

        updated = await update_profile(
            session,
            user_id,
            {
                "display_name": "Test Student",
                "timezone": "America/Chicago",
            },
        )

        assert updated is not None

    async with database.user_transaction(user_id) as session:
        second = await get_or_create_profile(
            session,
            user_id,
        )

        assert second.id == user_id
        assert second.created_at == created_at
        assert second.display_name == "Test Student"
        assert second.timezone == "America/Chicago"


async def test_profile_queries_concurrent_initialization(
    local_settings: Settings,
    users: tuple[UUID, UUID],
) -> None:
    user_id, _ = users

    database = Database(
        local_settings,
        pool_size=2,
    )

    barrier = Barrier(2)

    async def initialize() -> UUID:
        async with database.user_transaction(
            user_id,
        ) as session:
            await barrier.wait()

            profile = await get_or_create_profile(
                session,
                user_id,
            )

            return profile.id

    try:
        async with TaskGroup() as group:
            first = group.create_task(initialize())
            second = group.create_task(initialize())

        assert first.result() == user_id
        assert second.result() == user_id

        async with database.user_transaction(
            user_id,
        ) as session:
            ids = (
                await session.scalars(
                    select(Profile.id).where(
                        Profile.id == user_id,
                    )
                )
            ).all()

            assert ids == [user_id]

    finally:
        await database.close()


async def test_profile_queries_partial_update(
    database: Database,
    users: tuple[UUID, UUID],
) -> None:
    user_id, _ = users

    async with database.user_transaction(user_id) as session:
        await get_or_create_profile(
            session,
            user_id,
            for_update=True,
        )

        profile = await update_profile(
            session,
            user_id,
            {
                "display_name": "Ngoc",
                "timezone": "America/Chicago",
            },
        )

        assert profile is not None
        assert profile.display_name == "Ngoc"
        assert profile.timezone == "America/Chicago"
        assert profile.preferences == {
            "default_missing_policy": "zero",
        }

        profile = await update_profile(
            session,
            user_id,
            {"display_name": None},
        )

        assert profile is not None
        assert profile.display_name is None
        assert profile.timezone == "America/Chicago"

        previous_updated_at = profile.updated_at

        unchanged = await update_profile(
            session,
            user_id,
            {},
        )

        assert unchanged is not None
        assert unchanged.updated_at == previous_updated_at

    async with database.user_transaction(user_id) as session:
        persisted = await get_profile(
            session,
            user_id,
        )

        assert persisted is not None
        assert persisted.display_name is None
        assert persisted.timezone == "America/Chicago"


async def test_profile_queries_cross_user_isolation(
    database: Database,
    profiles: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles

    async with database.user_transaction(user_a) as session:
        own_profile = await get_profile(
            session,
            user_a,
        )

        assert own_profile is not None

        foreign_profile = await get_profile(
            session,
            user_b,
        )

        assert foreign_profile is None

        foreign_update = await update_profile(
            session,
            user_b,
            {"display_name": "Unauthorized change"},
        )

        assert foreign_update is None

    async with database.user_transaction(user_b) as session:
        profile = await get_profile(
            session,
            user_b,
        )

        assert profile is not None
        assert profile.display_name == "User B"


async def test_profile_service_initialization(
    database: Database,
    users: tuple[UUID, UUID],
) -> None:
    user_id, _ = users

    service = ProfileService(database)

    first = await service.get_profile(user_id)
    second = await service.get_profile(user_id)

    assert first == second
    assert first.id == user_id
    assert first.display_name is None
    assert first.timezone == "UTC"
    assert first.preferences.default_missing_policy == "zero"
    assert first.ai_consent_at is None


async def test_profile_service_merges_preferences(
    database: Database,
    users: tuple[UUID, UUID],
) -> None:
    user_id, _ = users

    async with database.user_transaction(user_id) as session:
        await get_or_create_profile(
            session,
            user_id,
        )

        await update_profile(
            session,
            user_id,
            {
                "preferences": {
                    "default_missing_policy": "zero",
                    "max_session_min": 90,
                    "daily_study_cap_min": 240,
                },
            },
        )

    service = ProfileService(database)

    profile = await service.patch_profile(
        user_id,
        {
            "preferences": {
                "default_missing_policy": "exclude",
            },
        },
    )

    assert profile.preferences.default_missing_policy == "exclude"

    async with database.user_transaction(user_id) as session:
        stored = await get_profile(
            session,
            user_id,
        )

        assert stored is not None
        assert stored.preferences == {
            "default_missing_policy": "exclude",
            "max_session_min": 90,
            "daily_study_cap_min": 240,
        }


async def test_profile_service_no_op_update(
    database: Database,
    users: tuple[UUID, UUID],
) -> None:
    user_id, _ = users

    service = ProfileService(database)

    initial = await service.get_profile(user_id)

    empty_patch = await service.patch_profile(
        user_id,
        {},
    )

    unchanged_patch = await service.patch_profile(
        user_id,
        {
            "display_name": None,
            "timezone": "UTC",
            "preferences": {
                "default_missing_policy": "zero",
            },
        },
    )

    empty_preferences = await service.patch_profile(
        user_id,
        {"preferences": {}},
    )

    assert empty_patch == initial
    assert unchanged_patch == initial
    assert empty_preferences == initial

    assert unchanged_patch.updated_at == initial.updated_at


async def test_live_profile_get_initializes_profile(
    live_profile_client: httpx.AsyncClient,
    live_profile_tokens: tuple[str, str],
    users: tuple[UUID, UUID],
    database: Database,
) -> None:
    user_id, _ = users
    token, _ = live_profile_tokens

    headers = {
        "Authorization": f"Bearer {token}",
    }

    async with database.user_transaction(user_id) as session:
        assert await get_profile(session, user_id) is None

    first = await live_profile_client.get(
        "/api/v1/me",
        headers=headers,
    )

    assert first.status_code == 200
    assert first.headers["Cache-Control"] == "no-store"

    body = first.json()

    assert body["id"] == str(user_id)
    assert body["display_name"] is None
    assert body["timezone"] == "UTC"
    assert body["preferences"] == {
        "default_missing_policy": "zero",
    }
    assert body["ai_consent_at"] is None

    second = await live_profile_client.get(
        "/api/v1/me",
        headers=headers,
    )

    assert second.status_code == 200
    assert second.json() == body

    async with database.user_transaction(user_id) as session:
        stored = await get_profile(
            session,
            user_id,
        )

        assert stored is not None
        assert stored.id == user_id


async def test_live_profile_patch_persists_changes(
    live_profile_client: httpx.AsyncClient,
    live_profile_tokens: tuple[str, str],
    users: tuple[UUID, UUID],
) -> None:
    user_id, _ = users
    token, _ = live_profile_tokens

    headers = {
        "Authorization": f"Bearer {token}",
    }

    first = await live_profile_client.patch(
        "/api/v1/me",
        headers=headers,
        json={
            "display_name": "  Ngoc  ",
            "timezone": "America/Chicago",
            "preferences": {
                "default_missing_policy": "exclude",
            },
        },
    )

    assert first.status_code == 200

    body = first.json()

    assert body["id"] == str(user_id)
    assert body["display_name"] == "Ngoc"
    assert body["timezone"] == "America/Chicago"

    assert body["preferences"] == {
        "default_missing_policy": "exclude",
    }

    second = await live_profile_client.patch(
        "/api/v1/me",
        headers=headers,
        json={"display_name": None},
    )

    assert second.status_code == 200

    updated = second.json()

    assert updated["display_name"] is None
    assert updated["timezone"] == "America/Chicago"
    assert updated["preferences"] == body["preferences"]
    assert updated["created_at"] == body["created_at"]

    empty_patch = await live_profile_client.patch(
        "/api/v1/me",
        headers=headers,
        json={},
    )

    assert empty_patch.status_code == 200
    assert empty_patch.json() == updated

    persisted = await live_profile_client.get(
        "/api/v1/me",
        headers=headers,
    )

    assert persisted.status_code == 200
    assert persisted.json() == updated


async def test_live_profile_cross_user_isolation(
    live_profile_client: httpx.AsyncClient,
    live_profile_tokens: tuple[str, str],
    users: tuple[UUID, UUID],
) -> None:
    user_a, user_b = users
    token_a, token_b = live_profile_tokens

    headers_a = {
        "Authorization": f"Bearer {token_a}",
    }

    headers_b = {
        "Authorization": f"Bearer {token_b}",
    }

    response_a = await live_profile_client.patch(
        "/api/v1/me",
        headers=headers_a,
        json={
            "display_name": "Student A",
            "timezone": "America/Chicago",
        },
    )

    response_b = await live_profile_client.patch(
        "/api/v1/me",
        headers=headers_b,
        json={
            "display_name": "Student B",
            "timezone": "Asia/Ho_Chi_Minh",
        },
    )

    assert response_a.status_code == 200
    assert response_b.status_code == 200

    assert response_a.json()["id"] == str(user_a)
    assert response_b.json()["id"] == str(user_b)

    rejected = await live_profile_client.patch(
        "/api/v1/me",
        headers=headers_a,
        json={
            "id": str(user_b),
            "display_name": "Unauthorized change",
        },
    )

    assert rejected.status_code == 422

    persisted_a = await live_profile_client.get(
        "/api/v1/me",
        headers=headers_a,
    )

    persisted_b = await live_profile_client.get(
        "/api/v1/me",
        headers=headers_b,
    )

    assert persisted_a.status_code == 200
    assert persisted_b.status_code == 200

    assert persisted_a.json() == response_a.json()
    assert persisted_b.json() == response_b.json()


async def test_live_profile_concurrent_requests(
    live_profile_client: httpx.AsyncClient,
    live_profile_tokens: tuple[str, str],
    users: tuple[UUID, UUID],
) -> None:
    user_id, _ = users
    token, _ = live_profile_tokens

    headers = {
        "Authorization": f"Bearer {token}",
    }

    async with TaskGroup() as group:
        first_get = group.create_task(
            live_profile_client.get(
                "/api/v1/me",
                headers=headers,
            )
        )

        second_get = group.create_task(
            live_profile_client.get(
                "/api/v1/me",
                headers=headers,
            )
        )

    first = first_get.result()
    second = second_get.result()

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["id"] == str(user_id)

    async with TaskGroup() as group:
        first_patch = group.create_task(
            live_profile_client.patch(
                "/api/v1/me",
                headers=headers,
                json={
                    "timezone": "America/Chicago",
                },
            )
        )

        second_patch = group.create_task(
            live_profile_client.patch(
                "/api/v1/me",
                headers=headers,
                json={
                    "preferences": {
                        "default_missing_policy": "exclude",
                    },
                },
            )
        )

    assert first_patch.result().status_code == 200
    assert second_patch.result().status_code == 200

    final = await live_profile_client.get(
        "/api/v1/me",
        headers=headers,
    )

    assert final.status_code == 200

    body = final.json()

    assert body["id"] == str(user_id)
    assert body["timezone"] == "America/Chicago"

    assert body["preferences"] == {
        "default_missing_policy": "exclude",
    }
