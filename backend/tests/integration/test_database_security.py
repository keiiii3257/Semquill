import os
import secrets
from asyncio import Barrier, TaskGroup
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from semquill.api.main import create_app
from semquill.application.profile_service import ProfileService
from semquill.application.term_service import TermService
from semquill.application.term_types import (
    InvalidTermData,
    TermCreate,
    TermNotFound,
    TermVersionConflict,
)
from semquill.config import Settings
from semquill.db.models import Profile, Term
from semquill.db.queries.profiles import (
    get_or_create_profile,
    get_profile,
    update_profile,
)
from semquill.db.queries.terms import (
    create_term,
    get_term,
    list_terms,
    update_term,
)
from semquill.db.session import Database
from semquill.domain.term_pagination import TermCursor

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


def term_values(
    user_id: UUID,
    name: str = "Spring 2027",
) -> dict[str, object]:
    return {
        "user_id": user_id,
        "name": name,
        "start_date": date(2027, 1, 11),
        "end_date": date(2027, 5, 7),
        "timezone": "America/Chicago",
    }


@pytest.fixture
async def term_ids(
    database: Database,
    profiles: tuple[UUID, UUID],
) -> tuple[UUID, UUID]:
    user_a, user_b = profiles

    ids: list[UUID] = []

    for user_id, name in (
        (user_a, "Term A"),
        (user_b, "Term B"),
    ):
        async with database.user_transaction(user_id) as session:
            term_id = await session.scalar(
                insert(Term).values(**term_values(user_id, name)).returning(Term.id)
            )

            assert isinstance(term_id, UUID)

            ids.append(term_id)

    return ids[0], ids[1]


async def test_term_db_defaults(
    database: Database,
    profiles: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles

    async with database.user_transaction(user_a) as session:
        term = Term(
            user_id=user_a,
            name="Spring 2027",
            start_date=date(2027, 1, 11),
            end_date=date(2027, 5, 7),
            timezone="America/Chicago",
        )

        session.add(term)

        await session.flush()
        await session.refresh(term)

        assert isinstance(term.id, UUID)
        assert term.user_id == user_a
        assert term.version == 1

        assert term.archived_at is None
        assert term.deleted_at is None

        assert term.created_at.utcoffset() is not None
        assert term.updated_at.utcoffset() is not None
        assert term.created_at == term.updated_at


@pytest.mark.parametrize(
    ("field_name", "value", "constraint_name"),
    [
        (
            "end_date",
            date(2027, 1, 11),
            "ck_terms_date_range",
        ),
        (
            "end_date",
            date(2027, 1, 10),
            "ck_terms_date_range",
        ),
        (
            "version",
            0,
            "ck_terms_version",
        ),
        (
            "name",
            "   ",
            "ck_terms_name_length",
        ),
        (
            "name",
            "x" * 101,
            "ck_terms_name_length",
        ),
        (
            "timezone",
            "",
            "ck_terms_timezone_length",
        ),
        (
            "timezone",
            "x" * 256,
            "ck_terms_timezone_length",
        ),
    ],
)
async def test_term_db_constraints(
    database: Database,
    profiles: tuple[UUID, UUID],
    field_name: str,
    value: object,
    constraint_name: str,
) -> None:
    user_a, _ = profiles

    values = term_values(user_a)
    values[field_name] = value

    with pytest.raises(DBAPIError) as error:
        async with database.user_transaction(user_a) as session:
            await session.execute(insert(Term).values(**values))

    assert getattr(error.value.orig, "sqlstate", None) == "23514"

    diagnostic = getattr(error.value.orig, "diag", None)

    assert getattr(diagnostic, "constraint_name", None) == constraint_name

    assert await database.is_ready()


async def test_term_db_requires_profile(
    database: Database,
    users: tuple[UUID, UUID],
) -> None:
    user_a, _ = users

    with pytest.raises(DBAPIError) as error:
        async with database.user_transaction(user_a) as session:
            await session.execute(insert(Term).values(**term_values(user_a)))

    assert getattr(error.value.orig, "sqlstate", None) == "23503"

    diagnostic = getattr(error.value.orig, "diag", None)

    assert getattr(diagnostic, "constraint_name", None) == "fk_terms_profiles"


async def test_term_db_cross_user_isolation(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles
    term_a, term_b = term_ids

    async with database.user_transaction(user_a) as session:
        visible_ids = (await session.scalars(select(Term.id))).all()

        assert visible_ids == [term_a]

        other_term = await session.get(Term, term_b)

        assert other_term is None

        updated_id = await session.scalar(
            update(Term)
            .where(Term.id == term_b)
            .values(name="Unauthorized modification")
            .returning(Term.id)
        )

        assert updated_id is None

    async with database.user_transaction(user_b) as session:
        visible_ids = (await session.scalars(select(Term.id))).all()

        assert visible_ids == [term_b]

        own_term = await session.get(Term, term_b)

        assert own_term is not None
        assert own_term.name == "Term B"

        assert await session.get(Term, term_a) is None


async def test_term_db_cross_user_insert(
    database: Database,
    profiles: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles

    with pytest.raises(DBAPIError) as error:
        async with database.user_transaction(user_a) as session:
            await session.execute(insert(Term).values(**term_values(user_b)))

    assert getattr(error.value.orig, "sqlstate", None) == "42501"

    assert await database.is_ready()


async def test_term_db_ownership_reassignment(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles
    term_a, _ = term_ids

    with pytest.raises(DBAPIError) as error:
        async with database.user_transaction(user_a) as session:
            await session.execute(
                update(Term).where(Term.id == term_a).values(user_id=user_b)
            )

    assert getattr(error.value.orig, "sqlstate", None) == "42501"

    async with database.user_transaction(user_a) as session:
        term = await session.get(Term, term_a)

        assert term is not None
        assert term.user_id == user_a


@pytest.mark.parametrize(
    "identity",
    [
        None,
        "",
        "not-a-valid-uuid",
    ],
    ids=["missing", "empty", "malformed"],
)
async def test_term_db_invalid_identity(
    raw_engine: AsyncEngine,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
    identity: str | None,
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    async with raw_engine.begin() as connection:
        if identity is not None:
            await connection.execute(
                text(
                    """
                    SELECT pg_catalog.set_config(
                        'app.user_id',
                        :identity,
                        true
                    )
                    """
                ),
                {"identity": identity},
            )

        visible_ids = (await connection.scalars(select(Term.id))).all()

        assert visible_ids == []

        updated_id = await connection.scalar(
            update(Term)
            .where(Term.id == term_a)
            .values(name="Unauthorized modification")
            .returning(Term.id)
        )

        assert updated_id is None

    with pytest.raises(DBAPIError) as error:
        async with raw_engine.begin() as connection:
            if identity is not None:
                await connection.execute(
                    text(
                        """
                        SELECT pg_catalog.set_config(
                            'app.user_id',
                            :identity,
                            true
                        )
                        """
                    ),
                    {"identity": identity},
                )

            await connection.execute(insert(Term).values(**term_values(user_a)))

    assert getattr(error.value.orig, "sqlstate", None) == "42501"


async def test_term_db_physical_delete_denied(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    with pytest.raises(DBAPIError) as error:
        async with database.user_transaction(user_a) as session:
            await session.execute(delete(Term).where(Term.id == term_a))

    assert getattr(error.value.orig, "sqlstate", None) == "42501"

    async with database.user_transaction(user_a) as session:
        term = await session.get(Term, term_a)

        assert term is not None
        assert term.deleted_at is None


async def test_term_db_data_api_roles_denied(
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
                        'public.terms',
                        privilege
                    )
                )
                """
            )
        )

        assert restricted_access is True


async def test_term_db_soft_delete(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    async with database.user_transaction(user_a) as session:
        term = await session.get(Term, term_a)

        assert term is not None

        original_updated_at = term.updated_at

        assert term.version == 1
        assert term.deleted_at is None

    async with database.user_transaction(user_a) as session:
        await session.execute(
            update(Term)
            .where(Term.id == term_a)
            .values(
                deleted_at=func.now(),
                version=Term.version + 1,
            )
        )

    async with database.user_transaction(user_a) as session:
        term = await session.get(Term, term_a)

        assert term is not None
        assert term.deleted_at is not None
        assert term.version == 2
        assert term.updated_at > original_updated_at


async def test_term_queries_create_and_get(
    database: Database,
    profiles: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles

    async with database.user_transaction(user_a) as session:
        term = await create_term(
            session,
            user_a,
            name="Spring 2027",
            start_date=date(2027, 1, 11),
            end_date=date(2027, 5, 7),
            timezone="America/Chicago",
        )

        term_id = term.id

        assert term.version == 1
        assert term.user_id == user_a

    async with database.user_transaction(user_a) as session:
        retrieved = await get_term(
            session,
            user_a,
            term_id,
        )

        assert retrieved is not None
        assert retrieved.id == term_id
        assert retrieved.name == "Spring 2027"
        assert retrieved.timezone == "America/Chicago"


async def test_term_queries_cross_user_isolation(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles
    term_a, term_b = term_ids

    async with database.user_transaction(user_a) as session:
        terms = await list_terms(session, user_a)

        assert [term.id for term in terms] == [term_a]

        assert (
            await get_term(
                session,
                user_a,
                term_b,
            )
            is None
        )

        assert (
            await update_term(
                session,
                user_a,
                term_b,
                {"name": "Unauthorized"},
            )
            is None
        )

        # An incorrect owner argument must not bypass RLS.
        assert (
            await get_term(
                session,
                user_b,
                term_b,
            )
            is None
        )

    async with database.user_transaction(user_b) as session:
        term = await get_term(
            session,
            user_b,
            term_b,
        )

        assert term is not None
        assert term.name == "Term B"
        assert term.version == 1


async def test_term_queries_archive_and_delete(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    async with database.user_transaction(user_a) as session:
        archived = await update_term(
            session,
            user_a,
            term_a,
            {"archived_at": datetime.now(UTC)},
        )

        assert archived is not None
        assert archived.archived_at is not None
        assert archived.version == 2

        active_terms = await list_terms(
            session,
            user_a,
        )

        archived_terms = await list_terms(
            session,
            user_a,
            archived=True,
        )

        assert active_terms == []
        assert [term.id for term in archived_terms] == [term_a]

        assert (
            await get_term(
                session,
                user_a,
                term_a,
            )
            is not None
        )

    async with database.user_transaction(user_a) as session:
        restored = await update_term(
            session,
            user_a,
            term_a,
            {"archived_at": None},
        )

        assert restored is not None
        assert restored.archived_at is None
        assert restored.version == 3

    async with database.user_transaction(user_a) as session:
        deleted = await update_term(
            session,
            user_a,
            term_a,
            {"deleted_at": datetime.now(UTC)},
        )

        assert deleted is not None
        assert deleted.deleted_at is not None
        assert deleted.version == 4

    async with database.user_transaction(user_a) as session:
        assert (
            await get_term(
                session,
                user_a,
                term_a,
            )
            is None
        )

        assert (
            await list_terms(
                session,
                user_a,
            )
            == []
        )

        assert (
            await list_terms(
                session,
                user_a,
                archived=True,
            )
            == []
        )

        assert (
            await update_term(
                session,
                user_a,
                term_a,
                {"name": "Cannot restore deleted term"},
            )
            is None
        )


async def test_term_queries_empty_update(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    async with database.user_transaction(user_a) as session:
        original = await get_term(
            session,
            user_a,
            term_a,
        )

        assert original is not None

        previous_version = original.version
        previous_updated_at = original.updated_at

    async with database.user_transaction(user_a) as session:
        result = await update_term(
            session,
            user_a,
            term_a,
            {},
        )

        assert result is not None
        assert result.version == previous_version
        assert result.updated_at == previous_updated_at


async def test_term_queries_keyset_pagination(
    database: Database,
    profiles: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles

    created_at = datetime(
        2027,
        1,
        11,
        12,
        0,
        tzinfo=UTC,
    )

    ids: list[UUID] = []

    async with database.user_transaction(user_a) as session:
        for index in range(5):
            term_id = uuid4()

            await session.execute(
                insert(Term).values(
                    id=term_id,
                    **term_values(
                        user_a,
                        f"Term {index}",
                    ),
                    created_at=created_at,
                )
            )

            ids.append(term_id)

    async with database.user_transaction(user_b) as session:
        await session.execute(
            insert(Term).values(
                **term_values(user_b, "Other user's term"),
                created_at=created_at,
            )
        )

    expected_ids = sorted(ids, reverse=True)

    collected_ids: list[UUID] = []
    cursor: TermCursor | None = None

    for _ in range(3):
        async with database.user_transaction(user_a) as session:
            records = await list_terms(
                session,
                user_a,
                limit=2,
                cursor=cursor,
            )

            page = records[:2]

            collected_ids.extend(term.id for term in page)

            if len(records) <= 2:
                cursor = None
                break

            last = page[-1]

            cursor = TermCursor(
                created_at=last.created_at,
                id=last.id,
                archived=False,
            )

    assert collected_ids == expected_ids
    assert len(collected_ids) == 5
    assert len(set(collected_ids)) == 5
    assert cursor is None


async def test_term_service_initializes_profile(
    database: Database,
    users: tuple[UUID, UUID],
) -> None:
    user_a, _ = users

    service = TermService(database)

    data = await service.create_term(
        user_a,
        TermCreate(
            name=" Spring 2027 ",
            start_date=date(2027, 1, 11),
            end_date=date(2027, 5, 7),
            timezone="America/Chicago",
        ),
    )

    assert data.name == "Spring 2027"
    assert data.version == 1
    assert data.archived_at is None

    async with database.user_transaction(user_a) as session:
        profile = await session.get(Profile, user_a)

        assert profile is not None

        term = await get_term(
            session,
            user_a,
            data.id,
        )

        assert term is not None
        assert term.name == data.name


async def test_term_service_versioned_updates(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    service = TermService(database)

    original = await service.get_term(
        user_a,
        term_a,
    )

    updated = await service.patch_term(
        user_a,
        term_a,
        {"name": "Updated Term"},
        expected_version=1,
    )

    assert updated.name == "Updated Term"
    assert updated.version == 2
    assert updated.updated_at > original.updated_at

    with pytest.raises(TermVersionConflict):
        await service.patch_term(
            user_a,
            term_a,
            {"timezone": "UTC"},
            expected_version=1,
        )

    unchanged = await service.patch_term(
        user_a,
        term_a,
        {"name": " Updated Term "},
        expected_version=2,
    )

    assert unchanged == updated

    with pytest.raises(TermVersionConflict):
        await service.patch_term(
            user_a,
            term_a,
            {},
            expected_version=1,
        )

    assert (
        await service.get_term(
            user_a,
            term_a,
        )
        == updated
    )


async def test_term_service_invalid_update_rolls_back(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    service = TermService(database)

    original = await service.get_term(
        user_a,
        term_a,
    )

    with pytest.raises(InvalidTermData):
        await service.patch_term(
            user_a,
            term_a,
            {
                "name": "Invalid Update",
                "start_date": date(2027, 6, 1),
            },
        )

    assert (
        await service.get_term(
            user_a,
            term_a,
        )
        == original
    )

    assert await database.is_ready()


async def test_term_service_delete_lifecycle(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    service = TermService(database)

    await service.delete_term(
        user_a,
        term_a,
        expected_version=1,
    )

    archived = await service.get_term(
        user_a,
        term_a,
    )

    assert archived.archived_at is not None
    assert archived.version == 2

    await service.delete_term(
        user_a,
        term_a,
        expected_version=2,
    )

    assert (
        await service.get_term(
            user_a,
            term_a,
        )
        == archived
    )

    restored = await service.patch_term(
        user_a,
        term_a,
        {"archived": False},
        expected_version=2,
    )

    assert restored.archived_at is None
    assert restored.version == 3

    with pytest.raises(TermVersionConflict):
        await service.delete_term(
            user_a,
            term_a,
            hard=True,
            expected_version=2,
        )

    await service.delete_term(
        user_a,
        term_a,
        hard=True,
        expected_version=3,
    )

    with pytest.raises(TermNotFound):
        await service.get_term(
            user_a,
            term_a,
        )

    assert (await service.list_terms(user_a)).data == ()

    async with database.user_transaction(user_a) as session:
        stored = await session.get(Term, term_a)

        assert stored is not None
        assert stored.deleted_at is not None
        assert stored.version == 4


async def test_term_service_cross_user_isolation(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles
    term_a, term_b = term_ids

    service = TermService(database)

    page = await service.list_terms(user_a)

    assert [term.id for term in page.data] == [term_a]

    with pytest.raises(TermNotFound):
        await service.get_term(user_a, term_b)

    with pytest.raises(TermNotFound):
        await service.patch_term(
            user_a,
            term_b,
            {"name": "Unauthorized"},
        )

    with pytest.raises(TermNotFound):
        await service.delete_term(
            user_a,
            term_b,
            hard=True,
        )

    own_term = await service.get_term(
        user_b,
        term_b,
    )

    assert own_term.name == "Term B"
    assert own_term.version == 1


async def test_term_service_pagination(
    database: Database,
    profiles: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles

    service = TermService(database)

    expected_ids: set[UUID] = set()

    for index in range(5):
        term = await service.create_term(
            user_a,
            TermCreate(
                name=f"Term {index}",
                start_date=date(2027, 1, 11),
                end_date=date(2027, 5, 7),
                timezone="America/Chicago",
            ),
        )

        expected_ids.add(term.id)

    collected_ids: list[UUID] = []
    cursor: str | None = None
    page_sizes: list[int] = []

    for _ in range(3):
        page = await service.list_terms(
            user_a,
            limit=2,
            cursor=cursor,
        )

        page_sizes.append(len(page.data))

        collected_ids.extend(term.id for term in page.data)

        cursor = page.next_cursor

        if cursor is None:
            break

    assert page_sizes == [2, 2, 1]
    assert set(collected_ids) == expected_ids
    assert len(collected_ids) == 5
    assert cursor is None


async def test_term_service_concurrent_updates(
    local_settings: Settings,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    database = Database(
        local_settings,
        pool_size=2,
    )

    service = TermService(database)
    barrier = Barrier(2)

    async def modify(name: str) -> bool:
        await barrier.wait()

        try:
            await service.patch_term(
                user_a,
                term_a,
                {"name": name},
                expected_version=1,
            )

            return True

        except TermVersionConflict:
            return False

    try:
        async with TaskGroup() as group:
            first = group.create_task(modify("Concurrent Update A"))

            second = group.create_task(modify("Concurrent Update B"))

        results = [
            first.result(),
            second.result(),
        ]

        assert results.count(True) == 1
        assert results.count(False) == 1

        final = await service.get_term(
            user_a,
            term_a,
        )

        assert final.version == 2

        assert final.name in {
            "Concurrent Update A",
            "Concurrent Update B",
        }

    finally:
        await database.close()


async def create_live_term(
    client: httpx.AsyncClient,
    token: str,
    *,
    name: str = "Spring 2027",
) -> httpx.Response:
    """Create a term through the real authenticated API."""
    response = await client.post(
        "/api/v1/terms",
        headers={
            "Authorization": f"Bearer {token}",
        },
        json={
            "name": name,
            "start_date": "2027-01-11",
            "end_date": "2027-05-07",
            "timezone": "America/Chicago",
        },
    )

    assert response.status_code == 201

    return response


async def test_live_term_create_initializes_profile(
    live_profile_client: httpx.AsyncClient,
    live_profile_tokens: tuple[str, str],
    users: tuple[UUID, UUID],
    database: Database,
) -> None:
    user_a, _ = users
    token_a, _ = live_profile_tokens

    headers = {
        "Authorization": f"Bearer {token_a}",
    }

    async with database.user_transaction(user_a) as session:
        assert (
            await get_profile(
                session,
                user_a,
            )
            is None
        )

    initial_list = await live_profile_client.get(
        "/api/v1/terms",
        headers=headers,
    )

    assert initial_list.status_code == 200
    assert initial_list.json() == {
        "data": [],
        "next_cursor": None,
    }

    invalid = await live_profile_client.post(
        "/api/v1/terms",
        headers=headers,
        json={
            "name": "Invalid Term",
            "start_date": "2027-06-01",
            "end_date": "2027-05-07",
            "timezone": "America/Chicago",
        },
    )

    assert invalid.status_code == 422

    async with database.user_transaction(user_a) as session:
        assert (
            await get_profile(
                session,
                user_a,
            )
            is None
        )

    created = await create_live_term(
        live_profile_client,
        token_a,
        name="  Spring 2027  ",
    )

    body = created.json()

    term_id = UUID(body["id"])
    term_url = f"/api/v1/terms/{term_id}"

    assert body["name"] == "Spring 2027"
    assert body["version"] == 1
    assert body["archived_at"] is None

    assert "user_id" not in body
    assert "deleted_at" not in body

    assert created.headers["Location"] == term_url
    assert created.headers["ETag"] == '"1"'
    assert created.headers["Cache-Control"] == "no-store"

    retrieved = await live_profile_client.get(
        term_url,
        headers=headers,
    )

    assert retrieved.status_code == 200
    assert retrieved.json() == body

    async with database.user_transaction(user_a) as session:
        profile = await get_profile(
            session,
            user_a,
        )

        term = await get_term(
            session,
            user_a,
            term_id,
        )

        assert profile is not None
        assert term is not None
        assert term.user_id == user_a
        assert term.name == "Spring 2027"
        assert term.version == 1


async def test_live_term_conditional_updates(
    live_profile_client: httpx.AsyncClient,
    live_profile_tokens: tuple[str, str],
) -> None:
    token_a, _ = live_profile_tokens

    headers = {
        "Authorization": f"Bearer {token_a}",
    }

    created = await create_live_term(
        live_profile_client,
        token_a,
    )

    term_url = created.headers["Location"]

    cached = await live_profile_client.get(
        term_url,
        headers={
            **headers,
            "If-None-Match": '"1"',
        },
    )

    assert cached.status_code == 304
    assert cached.content == b""
    assert cached.headers["ETag"] == '"1"'

    updated = await live_profile_client.patch(
        term_url,
        headers={
            **headers,
            "If-Match": '"1"',
        },
        json={
            "name": "Spring Semester 2027",
        },
    )

    assert updated.status_code == 200
    assert updated.headers["ETag"] == '"2"'
    assert updated.json()["version"] == 2

    stale = await live_profile_client.patch(
        term_url,
        headers={
            **headers,
            "If-Match": '"1"',
        },
        json={
            "timezone": "UTC",
        },
    )

    assert stale.status_code == 412
    assert stale.json()["code"] == "precondition_failed"

    refreshed = await live_profile_client.get(
        term_url,
        headers={
            **headers,
            "If-None-Match": '"1"',
        },
    )

    assert refreshed.status_code == 200
    assert refreshed.headers["ETag"] == '"2"'
    assert refreshed.json() == updated.json()

    no_op = await live_profile_client.patch(
        term_url,
        headers={
            **headers,
            "If-Match": '"2"',
        },
        json={
            "name": " Spring Semester 2027 ",
        },
    )

    assert no_op.status_code == 200
    assert no_op.headers["ETag"] == '"2"'
    assert no_op.json() == updated.json()

    invalid = await live_profile_client.patch(
        term_url,
        headers={
            **headers,
            "If-Match": '"2"',
        },
        json={
            "start_date": "2027-06-01",
        },
    )

    assert invalid.status_code == 422

    assert invalid.json()["errors"][0]["pointer"] == "/end_date"

    persisted = await live_profile_client.get(
        term_url,
        headers=headers,
    )

    assert persisted.status_code == 200
    assert persisted.json() == updated.json()


async def test_live_term_delete_lifecycle(
    live_profile_client: httpx.AsyncClient,
    live_profile_tokens: tuple[str, str],
    users: tuple[UUID, UUID],
    database: Database,
) -> None:
    user_a, _ = users
    token_a, _ = live_profile_tokens

    headers = {
        "Authorization": f"Bearer {token_a}",
    }

    created = await create_live_term(
        live_profile_client,
        token_a,
    )

    term_id = UUID(created.json()["id"])
    term_url = created.headers["Location"]

    archived = await live_profile_client.delete(
        term_url,
        headers={
            **headers,
            "If-Match": '"1"',
        },
    )

    assert archived.status_code == 204
    assert archived.content == b""

    archived_get = await live_profile_client.get(
        term_url,
        headers=headers,
    )

    assert archived_get.status_code == 200
    assert archived_get.json()["archived_at"] is not None
    assert archived_get.json()["version"] == 2

    active_list = await live_profile_client.get(
        "/api/v1/terms",
        headers=headers,
    )

    archived_list = await live_profile_client.get(
        "/api/v1/terms",
        headers=headers,
        params={"archived": "true"},
    )

    assert active_list.status_code == 200
    assert active_list.json()["data"] == []

    assert archived_list.status_code == 200
    assert [term["id"] for term in archived_list.json()["data"]] == [str(term_id)]

    repeated = await live_profile_client.delete(
        term_url,
        headers={
            **headers,
            "If-Match": '"2"',
        },
    )

    assert repeated.status_code == 204

    unchanged = await live_profile_client.get(
        term_url,
        headers=headers,
    )

    assert unchanged.json() == archived_get.json()

    restored = await live_profile_client.patch(
        term_url,
        headers={
            **headers,
            "If-Match": '"2"',
        },
        json={
            "archived": False,
        },
    )

    assert restored.status_code == 200
    assert restored.json()["archived_at"] is None
    assert restored.json()["version"] == 3

    stale_delete = await live_profile_client.delete(
        term_url,
        headers={
            **headers,
            "If-Match": '"2"',
        },
        params={"hard": "true"},
    )

    assert stale_delete.status_code == 412

    deleted = await live_profile_client.delete(
        term_url,
        headers={
            **headers,
            "If-Match": '"3"',
        },
        params={"hard": "true"},
    )

    assert deleted.status_code == 204
    assert deleted.content == b""

    missing = await live_profile_client.get(
        term_url,
        headers=headers,
    )

    assert missing.status_code == 404

    final_list = await live_profile_client.get(
        "/api/v1/terms",
        headers=headers,
    )

    assert final_list.status_code == 200
    assert final_list.json()["data"] == []

    async with database.user_transaction(user_a) as session:
        stored = await session.get(Term, term_id)

        assert stored is not None
        assert stored.deleted_at is not None
        assert stored.version == 4


async def test_live_term_cross_user_isolation(
    live_profile_client: httpx.AsyncClient,
    live_profile_tokens: tuple[str, str],
) -> None:
    token_a, token_b = live_profile_tokens

    headers_a = {
        "Authorization": f"Bearer {token_a}",
    }

    headers_b = {
        "Authorization": f"Bearer {token_b}",
    }

    created_a = await create_live_term(
        live_profile_client,
        token_a,
        name="User A Term",
    )

    created_b = await create_live_term(
        live_profile_client,
        token_b,
        name="User B Term",
    )

    term_a_url = created_a.headers["Location"]
    term_b_url = created_b.headers["Location"]

    for method in ("GET", "PATCH", "DELETE"):
        response = await live_profile_client.request(
            method,
            term_b_url,
            headers={
                **headers_a,
                "If-None-Match": "*",
            },
            json=({"name": "Unauthorized Update"} if method == "PATCH" else None),
            params=({"hard": "true"} if method == "DELETE" else None),
        )

        assert response.status_code == 404
        assert response.json()["code"] == "not_found"

    reverse = await live_profile_client.get(
        term_a_url,
        headers=headers_b,
    )

    assert reverse.status_code == 404

    list_a = await live_profile_client.get(
        "/api/v1/terms",
        headers=headers_a,
    )

    list_b = await live_profile_client.get(
        "/api/v1/terms",
        headers=headers_b,
    )

    assert list_a.status_code == 200
    assert list_b.status_code == 200

    assert list_a.json()["data"] == [
        created_a.json(),
    ]

    assert list_b.json()["data"] == [
        created_b.json(),
    ]

    unchanged_b = await live_profile_client.get(
        term_b_url,
        headers=headers_b,
    )

    assert unchanged_b.status_code == 200
    assert unchanged_b.json() == created_b.json()


async def test_live_term_pagination(
    live_profile_client: httpx.AsyncClient,
    live_profile_tokens: tuple[str, str],
) -> None:
    token_a, token_b = live_profile_tokens

    headers = {
        "Authorization": f"Bearer {token_a}",
    }

    expected_ids: set[str] = set()

    for index in range(5):
        response = await create_live_term(
            live_profile_client,
            token_a,
            name=f"Term {index}",
        )

        expected_ids.add(response.json()["id"])

    await create_live_term(
        live_profile_client,
        token_b,
        name="Other User's Term",
    )

    collected_ids: list[str] = []
    page_sizes: list[int] = []
    first_cursor: str | None = None
    cursor: str | None = None

    for _ in range(3):
        params: dict[str, str | int] = {
            "limit": 2,
        }

        if cursor is not None:
            params["cursor"] = cursor

        page = await live_profile_client.get(
            "/api/v1/terms",
            headers=headers,
            params=params,
        )

        assert page.status_code == 200

        body = page.json()

        page_sizes.append(len(body["data"]))

        collected_ids.extend(term["id"] for term in body["data"])

        cursor = body["next_cursor"]

        if first_cursor is None:
            assert isinstance(cursor, str)

            first_cursor = cursor

        if cursor is None:
            break

    assert page_sizes == [2, 2, 1]
    assert set(collected_ids) == expected_ids
    assert len(collected_ids) == 5
    assert cursor is None

    assert first_cursor is not None

    mismatched_filter = await live_profile_client.get(
        "/api/v1/terms",
        headers=headers,
        params={
            "archived": "true",
            "cursor": first_cursor,
        },
    )

    assert mismatched_filter.status_code == 400

    malformed = await live_profile_client.get(
        "/api/v1/terms",
        headers=headers,
        params={
            "cursor": "invalid-cursor",
        },
    )

    assert malformed.status_code == 400


async def test_live_term_concurrent_updates(
    live_profile_client: httpx.AsyncClient,
    live_profile_tokens: tuple[str, str],
) -> None:
    token_a, _ = live_profile_tokens

    headers = {
        "Authorization": f"Bearer {token_a}",
    }

    created = await create_live_term(
        live_profile_client,
        token_a,
    )

    term_url = created.headers["Location"]

    conditional_headers = {
        **headers,
        "If-Match": '"1"',
    }

    async with TaskGroup() as group:
        first = group.create_task(
            live_profile_client.patch(
                term_url,
                headers=conditional_headers,
                json={
                    "name": "Concurrent Update A",
                },
            )
        )

        second = group.create_task(
            live_profile_client.patch(
                term_url,
                headers=conditional_headers,
                json={
                    "name": "Concurrent Update B",
                },
            )
        )

    responses = [
        first.result(),
        second.result(),
    ]

    assert sorted(response.status_code for response in responses) == [200, 412]

    successful = next(response for response in responses if response.status_code == 200)

    assert successful.headers["ETag"] == '"2"'
    assert successful.json()["version"] == 2

    persisted = await live_profile_client.get(
        term_url,
        headers=headers,
    )

    assert persisted.status_code == 200
    assert persisted.json() == successful.json()

    # Requests without version preconditions must still
    # merge independent changes under row-level locking.
    async with TaskGroup() as group:
        name_update = group.create_task(
            live_profile_client.patch(
                term_url,
                headers=headers,
                json={
                    "name": "Final Term Name",
                },
            )
        )

        timezone_update = group.create_task(
            live_profile_client.patch(
                term_url,
                headers=headers,
                json={
                    "timezone": "Asia/Ho_Chi_Minh",
                },
            )
        )

    assert name_update.result().status_code == 200
    assert timezone_update.result().status_code == 200

    final = await live_profile_client.get(
        term_url,
        headers=headers,
    )

    assert final.status_code == 200

    assert final.json()["name"] == "Final Term Name"
    assert final.json()["timezone"] == "Asia/Ho_Chi_Minh"
    assert final.json()["version"] == 4
    assert final.headers["ETag"] == '"4"'
