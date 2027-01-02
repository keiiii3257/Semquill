import os
import secrets
import subprocess
from asyncio import (
    Barrier,
    Event,
    TaskGroup,
    get_running_loop,
    sleep,
    timeout,
    to_thread,
)
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from semquill.api.main import create_app
from semquill.application import course_service as course_service_module
from semquill.application import term_service as term_service_module
from semquill.application.course_service import CourseService
from semquill.application.course_types import (
    CourseCodeConflict,
    CourseCreate,
    CourseNotFound,
    CourseTermArchived,
    CourseTermNotFound,
    CourseVersionConflict,
    InvalidCourseQuery,
)
from semquill.application.profile_service import ProfileService
from semquill.application.term_service import TermService
from semquill.application.term_types import (
    InvalidTermData,
    TermCreate,
    TermHasCourses,
    TermNotFound,
    TermVersionConflict,
)
from semquill.config import Settings
from semquill.db.models import Course, Profile, Term
from semquill.db.queries.courses import (
    course_code_exists,
    create_course,
    get_course,
    list_courses,
    update_course,
)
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
from semquill.domain.course_pagination import CourseCursor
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


@pytest.mark.parametrize(
    "course_state",
    ["active", "archived", "deleted"],
)
async def test_term_service_delete_with_courses(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
    course_state: str,
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    service = TermService(database)

    async with database.user_transaction(user_a) as session:
        try:
            now = datetime.now(UTC)

            course = Course(
                user_id=user_a,
                term_id=term_a,
                code="CS 373",
                title="Software Engineering",
                archived_at=(now if course_state == "archived" else None),
                deleted_at=(now if course_state == "deleted" else None),
            )

            session.add(course)
            await session.flush()

            @asynccontextmanager
            async def scoped_user_transaction(
                user_id: UUID | None,
            ) -> AsyncIterator[AsyncSession]:
                assert user_id == user_a

                async with session.begin_nested():
                    yield session

            with monkeypatch.context() as patch:
                patch.setattr(
                    database,
                    "user_transaction",
                    scoped_user_transaction,
                )

                original = await service.get_term(
                    user_a,
                    term_a,
                )

                if course_state == "deleted":
                    await service.delete_term(
                        user_a,
                        term_a,
                        hard=True,
                        expected_version=original.version,
                    )

                    with pytest.raises(TermNotFound):
                        await service.get_term(
                            user_a,
                            term_a,
                        )

                    stored = await session.get(Term, term_a)

                    assert stored is not None
                    assert stored.deleted_at is not None
                    assert stored.version == original.version + 1

                else:
                    with pytest.raises(TermHasCourses):
                        await service.delete_term(
                            user_a,
                            term_a,
                            hard=True,
                            expected_version=original.version,
                        )

                    assert (
                        await service.get_term(
                            user_a,
                            term_a,
                        )
                        == original
                    )

                    await service.delete_term(
                        user_a,
                        term_a,
                        expected_version=original.version,
                    )

                    archived = await service.get_term(
                        user_a,
                        term_a,
                    )

                    assert archived.archived_at is not None
                    assert archived.version == original.version + 1

        finally:
            await session.rollback()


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


@asynccontextmanager
async def rollback_course_query_transaction(
    database: Database,
    user_id: UUID,
) -> AsyncIterator[AsyncSession]:
    """Execute course query tests without persisting test records."""
    async with database.user_transaction(user_id) as session:
        try:
            yield session
        finally:
            await session.rollback()


async def create_test_course(
    session: AsyncSession,
    user_id: UUID,
    term_id: UUID,
    code: str,
) -> Course:
    return await create_course(
        session,
        user_id,
        term_id=term_id,
        code=code,
        title=f"{code} Course",
        instructor=None,
        color="#64748B",
        credit_hours=Decimal("3.0"),
        missing_policy="inherit",
    )


async def test_course_queries_crud_and_ownership(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles
    term_a, _ = term_ids

    async with rollback_course_query_transaction(
        database,
        user_a,
    ) as session:
        course = await create_test_course(
            session,
            user_a,
            term_a,
            "CS 373",
        )

        course_id = course.id
        original_updated_at = course.updated_at

        assert course.user_id == user_a
        assert course.term_id == term_a
        assert course.version == 1
        assert course.credit_hours == Decimal("3.0")

        retrieved = await get_course(
            session,
            user_a,
            course_id,
            for_update=True,
        )

        assert retrieved is not None
        assert retrieved.id == course_id

        assert (
            await get_course(
                session,
                user_b,
                course_id,
            )
            is None
        )

        assert (
            await list_courses(
                session,
                user_b,
            )
            == []
        )

        assert (
            await update_course(
                session,
                user_b,
                course_id,
                {"title": "Unauthorized"},
            )
            is None
        )

        unchanged = await update_course(
            session,
            user_a,
            course_id,
            {},
        )

        assert unchanged is not None
        assert unchanged.version == 1
        assert unchanged.updated_at == original_updated_at

        updated = await update_course(
            session,
            user_a,
            course_id,
            {"title": "Software Engineering"},
        )

        assert updated is not None
        assert updated.title == "Software Engineering"
        assert updated.version == 2

        deleted = await update_course(
            session,
            user_a,
            course_id,
            {"deleted_at": datetime.now(UTC)},
        )

        assert deleted is not None
        assert deleted.version == 3

        assert (
            await get_course(
                session,
                user_a,
                course_id,
            )
            is None
        )


async def test_course_queries_filtering(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    async with rollback_course_query_transaction(
        database,
        user_a,
    ) as session:
        archived_term = await create_term(
            session,
            user_a,
            name="Archived Semester",
            start_date=date(2026, 8, 24),
            end_date=date(2026, 12, 15),
            timezone="America/Chicago",
        )

        active = await create_test_course(
            session,
            user_a,
            term_a,
            "CS 373",
        )

        archived = await create_test_course(
            session,
            user_a,
            term_a,
            "CS 429",
        )

        deleted = await create_test_course(
            session,
            user_a,
            term_a,
            "CS 331",
        )

        historical = await create_test_course(
            session,
            user_a,
            archived_term.id,
            "CS 314",
        )

        historical_archived = await create_test_course(
            session,
            user_a,
            archived_term.id,
            "CS 311",
        )

        now = datetime.now(UTC)

        await update_course(
            session,
            user_a,
            archived.id,
            {"archived_at": now},
        )

        await update_course(
            session,
            user_a,
            deleted.id,
            {"deleted_at": now},
        )

        await update_course(
            session,
            user_a,
            historical_archived.id,
            {"archived_at": now},
        )

        await update_term(
            session,
            user_a,
            archived_term.id,
            {"archived_at": now},
        )

        assert [course.id for course in await list_courses(session, user_a)] == [
            active.id
        ]

        assert [
            course.id
            for course in await list_courses(
                session,
                user_a,
                archived=True,
            )
        ] == [archived.id]

        assert [
            course.id
            for course in await list_courses(
                session,
                user_a,
                term_id=archived_term.id,
            )
        ] == [historical.id]

        assert [
            course.id
            for course in await list_courses(
                session,
                user_a,
                term_id=archived_term.id,
                archived=True,
            )
        ] == [historical_archived.id]


async def test_course_queries_pagination(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    async with rollback_course_query_transaction(
        database,
        user_a,
    ) as session:
        courses = [
            await create_test_course(
                session,
                user_a,
                term_a,
                f"CS {index}",
            )
            for index in range(3)
        ]

        expected = sorted(
            courses,
            key=lambda course: (
                course.created_at,
                course.id,
            ),
            reverse=True,
        )

        first_page = await list_courses(
            session,
            user_a,
            term_id=term_a,
            limit=1,
        )

        # One requested record plus one lookahead record.
        assert len(first_page) == 2
        assert first_page[0].id == expected[0].id
        assert first_page[1].id == expected[1].id

        cursor = CourseCursor(
            created_at=first_page[0].created_at,
            id=first_page[0].id,
            archived=False,
            term_id=term_a,
        )

        second_page = await list_courses(
            session,
            user_a,
            term_id=term_a,
            limit=1,
            cursor=cursor,
        )

        assert [course.id for course in second_page] == [
            expected[1].id,
            expected[2].id,
        ]

        with pytest.raises(ValueError):
            await list_courses(
                session,
                user_a,
                archived=True,
                term_id=term_a,
                cursor=cursor,
            )

        with pytest.raises(ValueError):
            await list_courses(
                session,
                user_a,
                cursor=cursor,
            )


async def test_course_queries_code_conflict(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    async with rollback_course_query_transaction(
        database,
        user_a,
    ) as session:
        course = await create_test_course(
            session,
            user_a,
            term_a,
            "CS 373",
        )

        assert await course_code_exists(
            session,
            user_a,
            term_a,
            "cs 373",
        )

        assert not await course_code_exists(
            session,
            user_a,
            term_a,
            "cs 373",
            exclude_course_id=course.id,
        )

        # The database must reject duplicates independently
        # of application-level duplicate checking.
        with pytest.raises(DBAPIError) as error:
            async with session.begin_nested():
                await create_test_course(
                    session,
                    user_a,
                    term_a,
                    "cs 373",
                )

        assert (
            getattr(
                error.value.orig,
                "sqlstate",
                None,
            )
            == "23505"
        )

        await update_course(
            session,
            user_a,
            course.id,
            {"archived_at": datetime.now(UTC)},
        )

        assert await course_code_exists(
            session,
            user_a,
            term_a,
            "CS 373",
        )

        await update_course(
            session,
            user_a,
            course.id,
            {"deleted_at": datetime.now(UTC)},
        )

        assert not await course_code_exists(
            session,
            user_a,
            term_a,
            "CS 373",
        )

        replacement = await create_test_course(
            session,
            user_a,
            term_a,
            "cs 373",
        )

        assert replacement.id != course.id


@asynccontextmanager
async def rollback_course_service_transaction(
    database: Database,
    user_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AsyncSession]:
    """Test service operations without persisting course records."""
    async with rollback_course_query_transaction(
        database,
        user_id,
    ) as session:

        @asynccontextmanager
        async def scoped_user_transaction(
            transaction_user_id: UUID | None,
        ) -> AsyncIterator[AsyncSession]:
            assert transaction_user_id == user_id

            async with session.begin_nested():
                yield session

        with monkeypatch.context() as patch:
            patch.setattr(
                database,
                "user_transaction",
                scoped_user_transaction,
            )

            yield session


async def test_course_service_lifecycle(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    service = CourseService(database)

    async with rollback_course_service_transaction(
        database,
        user_a,
        monkeypatch,
    ):
        created = await service.create_course(
            user_a,
            CourseCreate(
                term_id=term_a,
                code="  CS 373  ",
                title="Software Engineering",
                credit_hours=Decimal("3.0"),
            ),
        )

        assert created.code == "CS 373"
        assert created.version == 1

        assert await service.get_course(user_a, created.id) == created

        unchanged = await service.patch_course(
            user_a,
            created.id,
            {"code": " CS 373 "},
            expected_version=1,
        )

        assert unchanged == created

        updated = await service.patch_course(
            user_a,
            created.id,
            {
                "instructor": "Glenn Downing",
                "color": "#bf5700",
                "missing_policy": "exclude",
            },
            expected_version=1,
        )

        assert updated.version == 2
        assert updated.instructor == "Glenn Downing"
        assert updated.color == "#BF5700"
        assert updated.missing_policy == "exclude"

        with pytest.raises(CourseVersionConflict):
            await service.patch_course(
                user_a,
                created.id,
                {"title": "Stale Update"},
                expected_version=1,
            )

        assert await service.get_course(user_a, created.id) == updated

        await service.delete_course(
            user_a,
            created.id,
            expected_version=2,
        )

        archived = await service.get_course(
            user_a,
            created.id,
        )

        assert archived.archived_at is not None
        assert archived.version == 3

        await service.delete_course(
            user_a,
            created.id,
            expected_version=3,
        )

        assert await service.get_course(user_a, created.id) == archived

        restored = await service.patch_course(
            user_a,
            created.id,
            {
                "archived": False,
                "instructor": None,
                "credit_hours": None,
            },
            expected_version=3,
        )

        assert restored.archived_at is None
        assert restored.instructor is None
        assert restored.credit_hours is None
        assert restored.version == 4

        await service.delete_course(
            user_a,
            created.id,
            hard=True,
            expected_version=4,
        )

        with pytest.raises(CourseNotFound):
            await service.get_course(
                user_a,
                created.id,
            )

        assert (
            await service.list_courses(
                user_a,
                term_id=term_a,
            )
        ).data == ()


async def test_course_service_parent_validation(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, _ = profiles
    _, term_b = term_ids

    service = CourseService(database)
    term_service = TermService(database)

    async with rollback_course_service_transaction(
        database,
        user_a,
        monkeypatch,
    ):
        archived_term = await term_service.create_term(
            user_a,
            TermCreate(
                name="Archived Semester",
                start_date=date(2026, 8, 24),
                end_date=date(2026, 12, 15),
                timezone="America/Chicago",
            ),
        )

        await term_service.delete_term(
            user_a,
            archived_term.id,
        )

        for inaccessible_term_id in (uuid4(), term_b):
            with pytest.raises(CourseTermNotFound):
                await service.create_course(
                    user_a,
                    CourseCreate(
                        term_id=inaccessible_term_id,
                        code="CS 373",
                        title="Software Engineering",
                    ),
                )

            with pytest.raises(CourseTermNotFound):
                await service.list_courses(
                    user_a,
                    term_id=inaccessible_term_id,
                )

        with pytest.raises(CourseTermArchived):
            await service.create_course(
                user_a,
                CourseCreate(
                    term_id=archived_term.id,
                    code="CS 373",
                    title="Software Engineering",
                ),
            )

        assert (
            await service.list_courses(
                user_a,
                term_id=archived_term.id,
            )
        ).data == ()

        await term_service.delete_term(
            user_a,
            archived_term.id,
            hard=True,
        )

        with pytest.raises(CourseTermNotFound):
            await service.create_course(
                user_a,
                CourseCreate(
                    term_id=archived_term.id,
                    code="CS 373",
                    title="Software Engineering",
                ),
            )


async def test_course_service_movement(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, _ = profiles
    term_a, term_b = term_ids

    service = CourseService(database)
    term_service = TermService(database)

    async with rollback_course_service_transaction(
        database,
        user_a,
        monkeypatch,
    ):
        destination = await term_service.create_term(
            user_a,
            TermCreate(
                name="Fall 2027",
                start_date=date(2027, 8, 23),
                end_date=date(2027, 12, 15),
                timezone="America/Chicago",
            ),
        )

        archived_term = await term_service.create_term(
            user_a,
            TermCreate(
                name="Archived Term",
                start_date=date(2026, 8, 24),
                end_date=date(2026, 12, 15),
                timezone="America/Chicago",
            ),
        )

        await term_service.delete_term(
            user_a,
            archived_term.id,
        )

        original = await service.create_course(
            user_a,
            CourseCreate(
                term_id=term_a,
                code="CS 373",
                title="Software Engineering",
            ),
        )

        conflicting = await service.create_course(
            user_a,
            CourseCreate(
                term_id=destination.id,
                code="cs 373",
                title="Conflicting Course",
            ),
        )

        with pytest.raises(CourseCodeConflict):
            await service.patch_course(
                user_a,
                original.id,
                {"term_id": destination.id},
                expected_version=1,
            )

        with pytest.raises(CourseTermArchived):
            await service.patch_course(
                user_a,
                original.id,
                {"term_id": archived_term.id},
                expected_version=1,
            )

        with pytest.raises(CourseTermNotFound):
            await service.patch_course(
                user_a,
                original.id,
                {"term_id": term_b},
                expected_version=1,
            )

        assert await service.get_course(user_a, original.id) == original

        await service.delete_course(
            user_a,
            conflicting.id,
            hard=True,
        )

        moved = await service.patch_course(
            user_a,
            original.id,
            {"term_id": destination.id},
            expected_version=1,
        )

        assert moved.term_id == destination.id
        assert moved.version == 2
        assert moved.id == original.id

        assert (
            await service.list_courses(
                user_a,
                term_id=term_a,
            )
        ).data == ()

        assert (
            await service.list_courses(
                user_a,
                term_id=destination.id,
            )
        ).data == (moved,)

        # Source term is now empty and can be logically deleted.
        await term_service.delete_term(
            user_a,
            term_a,
            hard=True,
        )


async def test_course_service_pagination(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    service = CourseService(database)

    async with rollback_course_service_transaction(
        database,
        user_a,
        monkeypatch,
    ):
        expected_ids: set[UUID] = set()

        for index in range(3):
            course = await service.create_course(
                user_a,
                CourseCreate(
                    term_id=term_a,
                    code=f"CS {index}",
                    title=f"Course {index}",
                ),
            )

            expected_ids.add(course.id)

        first_page = await service.list_courses(
            user_a,
            term_id=term_a,
            limit=2,
        )

        assert len(first_page.data) == 2
        assert first_page.next_cursor is not None

        second_page = await service.list_courses(
            user_a,
            term_id=term_a,
            limit=2,
            cursor=first_page.next_cursor,
        )

        assert len(second_page.data) == 1
        assert second_page.next_cursor is None

        actual_ids = {course.id for course in first_page.data + second_page.data}

        assert actual_ids == expected_ids

        with pytest.raises(InvalidCourseQuery):
            await service.list_courses(
                user_a,
                term_id=term_a,
                archived=True,
                cursor=first_page.next_cursor,
            )

        with pytest.raises(InvalidCourseQuery):
            await service.list_courses(
                user_a,
                cursor=first_page.next_cursor,
            )


async def test_course_service_database_duplicate_translation(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    service = CourseService(database)

    async with rollback_course_service_transaction(
        database,
        user_a,
        monkeypatch,
    ):
        original = await service.create_course(
            user_a,
            CourseCreate(
                term_id=term_a,
                code="CS 373",
                title="Software Engineering",
            ),
        )

        with monkeypatch.context() as patch:
            patch.setattr(
                course_service_module,
                "course_code_exists",
                AsyncMock(return_value=False),
            )

            with pytest.raises(CourseCodeConflict):
                await service.create_course(
                    user_a,
                    CourseCreate(
                        term_id=term_a,
                        code="cs 373",
                        title="Duplicate Course",
                    ),
                )

        assert await service.get_course(user_a, original.id) == original

        another = await service.create_course(
            user_a,
            CourseCreate(
                term_id=term_a,
                code="CS 331",
                title="Algorithms",
            ),
        )

        assert another.id != original.id


@pytest.fixture
async def course_concurrency_database(
    local_settings: Settings,
    local_accounts: tuple[LocalAuthAccount, LocalAuthAccount],
) -> AsyncIterator[Database]:
    """Provide independent connections and clean committed test courses."""
    db = Database(
        local_settings,
        pool_size=3,
    )

    try:
        yield db

    finally:
        await db.close()

        account_a, account_b = local_accounts

        # Only remove courses belonging to synthetic Auth test accounts.
        cleanup_sql = f"""
            DELETE FROM public.courses AS course
            USING auth.users AS auth_user
            WHERE course.user_id = auth_user.id
              AND course.user_id IN (
                  '{account_a.id}'::uuid,
                  '{account_b.id}'::uuid
              )
              AND auth_user.email LIKE
                  'semquill-rls-%@example.com';
        """

        try:
            await to_thread(
                subprocess.run,
                [
                    "docker",
                    "exec",
                    "-i",
                    "supabase_db_Semquill",
                    "psql",
                    "-X",
                    "-U",
                    "supabase_admin",
                    "-d",
                    "postgres",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-c",
                    cleanup_sql,
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )

        except subprocess.CalledProcessError as error:
            pytest.fail(
                f"Local concurrency test course cleanup failed: {error.stderr.strip()}",
                pytrace=False,
            )

        except (OSError, subprocess.TimeoutExpired) as error:
            pytest.fail(
                f"Local concurrency test course cleanup failed: {type(error).__name__}",
                pytrace=False,
            )


async def wait_for_database_block(
    database: Database,
    user_id: UUID,
    *,
    blocked_pid: int,
    blocker_pid: int,
) -> None:
    """Wait until PostgreSQL confirms the expected lock contention."""
    async with timeout(5):
        async with database.user_transaction(
            user_id,
        ) as session:
            while True:
                blocked = await session.scalar(
                    text(
                        """
                        SELECT :blocker_pid = ANY(
                            pg_catalog.pg_blocking_pids(
                                :blocked_pid
                            )
                        )
                        """
                    ),
                    {
                        "blocker_pid": blocker_pid,
                        "blocked_pid": blocked_pid,
                    },
                )

                if blocked is True:
                    return

                await sleep(0.01)


async def test_course_creation_wins_against_term_deletion(
    course_concurrency_database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    database = course_concurrency_database

    course_service = CourseService(database)
    term_service = TermService(database)

    original_term = await term_service.get_term(
        user_a,
        term_a,
    )

    loop = get_running_loop()

    creator_pid = loop.create_future()
    deleter_pid = loop.create_future()

    allow_creation = Event()

    original_course_get_term = get_term
    original_term_get_term = get_term

    async def gated_course_get_term(
        session: AsyncSession,
        user_id: UUID,
        term_id: UUID,
        *,
        for_update: bool = False,
    ) -> Term | None:
        term = await original_course_get_term(
            session,
            user_id,
            term_id,
            for_update=for_update,
        )

        assert term is not None
        assert for_update

        pid = await session.scalar(text("SELECT pg_backend_pid()"))

        assert isinstance(pid, int)

        creator_pid.set_result(pid)

        await allow_creation.wait()

        return term

    async def observed_term_get_term(
        session: AsyncSession,
        user_id: UUID,
        term_id: UUID,
        *,
        for_update: bool = False,
    ) -> Term | None:
        assert for_update

        pid = await session.scalar(text("SELECT pg_backend_pid()"))

        assert isinstance(pid, int)

        deleter_pid.set_result(pid)

        return await original_term_get_term(
            session,
            user_id,
            term_id,
            for_update=for_update,
        )

    async def attempt_deletion() -> None:
        with pytest.raises(TermHasCourses):
            await term_service.delete_term(
                user_a,
                term_a,
                hard=True,
            )

    with monkeypatch.context() as patch:
        patch.setattr(
            course_service_module,
            "get_term",
            gated_course_get_term,
        )

        patch.setattr(
            term_service_module,
            "get_term",
            observed_term_get_term,
        )

        async with timeout(15):
            async with TaskGroup() as group:
                creation_task = group.create_task(
                    course_service.create_course(
                        user_a,
                        CourseCreate(
                            term_id=term_a,
                            code="CS 373",
                            title="Software Engineering",
                        ),
                    )
                )

                first_pid = await creator_pid

                group.create_task(attempt_deletion())

                second_pid = await deleter_pid

                try:
                    assert first_pid != second_pid

                    await wait_for_database_block(
                        database,
                        user_a,
                        blocked_pid=second_pid,
                        blocker_pid=first_pid,
                    )

                finally:
                    allow_creation.set()

    created = creation_task.result()

    assert (
        await course_service.get_course(
            user_a,
            created.id,
        )
        == created
    )

    assert (
        await term_service.get_term(
            user_a,
            term_a,
        )
        == original_term
    )


async def test_term_deletion_wins_against_course_creation(
    course_concurrency_database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    database = course_concurrency_database

    course_service = CourseService(database)
    term_service = TermService(database)

    loop = get_running_loop()

    deleter_pid = loop.create_future()
    creator_pid = loop.create_future()

    allow_deletion = Event()

    original_term_get_term = get_term
    original_course_get_term = get_term

    async def gated_term_get_term(
        session: AsyncSession,
        user_id: UUID,
        term_id: UUID,
        *,
        for_update: bool = False,
    ) -> Term | None:
        term = await original_term_get_term(
            session,
            user_id,
            term_id,
            for_update=for_update,
        )

        assert term is not None
        assert for_update

        pid = await session.scalar(text("SELECT pg_backend_pid()"))

        assert isinstance(pid, int)

        deleter_pid.set_result(pid)

        await allow_deletion.wait()

        return term

    async def observed_course_get_term(
        session: AsyncSession,
        user_id: UUID,
        term_id: UUID,
        *,
        for_update: bool = False,
    ) -> Term | None:
        assert for_update

        pid = await session.scalar(text("SELECT pg_backend_pid()"))

        assert isinstance(pid, int)

        creator_pid.set_result(pid)

        return await original_course_get_term(
            session,
            user_id,
            term_id,
            for_update=for_update,
        )

    async def attempt_creation() -> None:
        with pytest.raises(CourseTermNotFound):
            await course_service.create_course(
                user_a,
                CourseCreate(
                    term_id=term_a,
                    code="CS 373",
                    title="Software Engineering",
                ),
            )

    with monkeypatch.context() as patch:
        patch.setattr(
            term_service_module,
            "get_term",
            gated_term_get_term,
        )

        patch.setattr(
            course_service_module,
            "get_term",
            observed_course_get_term,
        )

        async with timeout(15):
            async with TaskGroup() as group:
                group.create_task(
                    term_service.delete_term(
                        user_a,
                        term_a,
                        hard=True,
                    )
                )

                first_pid = await deleter_pid

                group.create_task(attempt_creation())

                second_pid = await creator_pid

                try:
                    assert first_pid != second_pid

                    await wait_for_database_block(
                        database,
                        user_a,
                        blocked_pid=second_pid,
                        blocker_pid=first_pid,
                    )

                finally:
                    allow_deletion.set()

    with pytest.raises(TermNotFound):
        await term_service.get_term(
            user_a,
            term_a,
        )

    assert (await course_service.list_courses(user_a)).data == ()


async def test_course_service_concurrent_movement(
    course_concurrency_database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids

    database = course_concurrency_database

    course_service = CourseService(database)
    term_service = TermService(database)

    destination = await term_service.create_term(
        user_a,
        TermCreate(
            name="Fall 2027",
            start_date=date(2027, 8, 23),
            end_date=date(2027, 12, 15),
            timezone="America/Chicago",
        ),
    )

    term_b = destination.id

    course_a = await course_service.create_course(
        user_a,
        CourseCreate(
            term_id=term_a,
            code="CS 373",
            title="Software Engineering",
        ),
    )

    course_b = await course_service.create_course(
        user_a,
        CourseCreate(
            term_id=term_b,
            code="CS 331",
            title="Algorithms",
        ),
    )

    expected_parent_order = sorted([term_a, term_b])

    first_parent_id = expected_parent_order[0]

    course_lock_barrier = Barrier(2)

    parent_lock_attempts: set[int] = set()
    parent_lock_orders: dict[int, list[UUID]] = {}

    both_attempted = Event()
    allow_first_movement = Event()

    first_lock_holder = get_running_loop().create_future()

    original_get_course = get_course
    original_get_term = get_term

    async def synchronized_get_course(
        session: AsyncSession,
        user_id: UUID,
        course_id: UUID,
        *,
        for_update: bool = False,
    ) -> Course | None:
        course = await original_get_course(
            session,
            user_id,
            course_id,
            for_update=for_update,
        )

        assert course is not None
        assert for_update

        # Both transactions must hold their respective course locks
        # before either starts acquiring parent term locks.
        await course_lock_barrier.wait()

        return course

    async def observed_get_term(
        session: AsyncSession,
        user_id: UUID,
        term_id: UUID,
        *,
        for_update: bool = False,
    ) -> Term | None:
        assert for_update

        pid = await session.scalar(text("SELECT pg_backend_pid()"))

        assert isinstance(pid, int)

        parent_lock_orders.setdefault(
            pid,
            [],
        ).append(term_id)

        if term_id == first_parent_id:
            parent_lock_attempts.add(pid)

            if len(parent_lock_attempts) == 2:
                both_attempted.set()

        term = await original_get_term(
            session,
            user_id,
            term_id,
            for_update=for_update,
        )

        if term_id == first_parent_id and not first_lock_holder.done():
            first_lock_holder.set_result(pid)

            await allow_first_movement.wait()

        return term

    with monkeypatch.context() as patch:
        patch.setattr(
            course_service_module,
            "get_course",
            synchronized_get_course,
        )

        patch.setattr(
            course_service_module,
            "get_term",
            observed_get_term,
        )

        async with timeout(15):
            async with TaskGroup() as group:
                move_a = group.create_task(
                    course_service.patch_course(
                        user_a,
                        course_a.id,
                        {"term_id": term_b},
                        expected_version=1,
                    )
                )

                move_b = group.create_task(
                    course_service.patch_course(
                        user_a,
                        course_b.id,
                        {"term_id": term_a},
                        expected_version=1,
                    )
                )

                try:
                    await both_attempted.wait()

                    blocking_pid = await first_lock_holder

                    waiting_pids = parent_lock_attempts - {blocking_pid}

                    assert len(waiting_pids) == 1

                    waiting_pid = next(iter(waiting_pids))

                    await wait_for_database_block(
                        database,
                        user_a,
                        blocked_pid=waiting_pid,
                        blocker_pid=blocking_pid,
                    )

                finally:
                    allow_first_movement.set()

    moved_a = move_a.result()
    moved_b = move_b.result()

    assert moved_a.term_id == term_b
    assert moved_b.term_id == term_a

    assert moved_a.version == 2
    assert moved_b.version == 2

    assert len(parent_lock_orders) == 2

    assert all(order == expected_parent_order for order in parent_lock_orders.values())

    assert (
        await course_service.list_courses(
            user_a,
            term_id=term_a,
        )
    ).data == (moved_b,)

    assert (
        await course_service.list_courses(
            user_a,
            term_id=term_b,
        )
    ).data == (moved_a,)


def course_values(
    user_id: UUID,
    term_id: UUID,
    code: str = "CS 373",
) -> dict[str, object]:
    """Return valid values for direct course insertion."""
    return {
        "user_id": user_id,
        "term_id": term_id,
        "code": code,
        "title": "Software Engineering",
    }


@pytest.fixture
async def course_security_ids(
    course_concurrency_database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> tuple[UUID, UUID]:
    """Create committed courses belonging to separate users."""
    user_a, user_b = profiles
    term_a, term_b = term_ids

    service = CourseService(course_concurrency_database)

    course_a = await service.create_course(
        user_a,
        CourseCreate(
            term_id=term_a,
            code="CS 373",
            title="Software Engineering",
        ),
    )

    course_b = await service.create_course(
        user_b,
        CourseCreate(
            term_id=term_b,
            code="CS 331",
            title="Algorithms",
        ),
    )

    return course_a.id, course_b.id


async def test_course_db_cross_user_isolation(
    database: Database,
    profiles: tuple[UUID, UUID],
    course_security_ids: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles
    course_a, course_b = course_security_ids

    async with database.user_transaction(user_a) as session:
        visible_ids = (await session.scalars(select(Course.id))).all()

        assert visible_ids == [course_a]

        assert await session.get(Course, course_b) is None

        updated_id = await session.scalar(
            update(Course)
            .where(Course.id == course_b)
            .values(title="Unauthorized modification")
            .returning(Course.id)
        )

        assert updated_id is None

    async with database.user_transaction(user_b) as session:
        visible_ids = (await session.scalars(select(Course.id))).all()

        assert visible_ids == [course_b]

        assert await session.get(Course, course_a) is None

        own_course = await session.get(Course, course_b)

        assert own_course is not None
        assert own_course.title == "Algorithms"
        assert own_course.version == 1


async def test_course_db_cross_user_insert(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles
    _, term_b = term_ids

    with pytest.raises(DBAPIError) as error:
        async with database.user_transaction(user_a) as session:
            await session.execute(
                insert(Course).values(
                    **course_values(
                        user_b,
                        term_b,
                    )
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

    assert await database.is_ready()

    async with database.user_transaction(user_b) as session:
        visible_ids = (await session.scalars(select(Course.id))).all()

        assert visible_ids == []


async def test_course_db_ownership_reassignment(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
    course_security_ids: tuple[UUID, UUID],
) -> None:
    user_a, user_b = profiles
    term_a, term_b = term_ids
    course_a, _ = course_security_ids

    with pytest.raises(DBAPIError) as error:
        async with database.user_transaction(user_a) as session:
            await session.execute(
                update(Course)
                .where(Course.id == course_a)
                .values(
                    user_id=user_b,
                    term_id=term_b,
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

    async with database.user_transaction(user_a) as session:
        course = await session.get(Course, course_a)

        assert course is not None
        assert course.user_id == user_a
        assert course.term_id == term_a
        assert course.version == 1


async def test_course_db_cross_user_term_insert(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    _, term_b = term_ids

    with pytest.raises(DBAPIError) as error:
        async with database.user_transaction(user_a) as session:
            await session.execute(
                insert(Course).values(
                    **course_values(
                        user_a,
                        term_b,
                    )
                )
            )

    assert (
        getattr(
            error.value.orig,
            "sqlstate",
            None,
        )
        == "23503"
    )

    assert await database.is_ready()


async def test_course_db_cross_user_term_movement(
    database: Database,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
    course_security_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    term_a, term_b = term_ids
    course_a, _ = course_security_ids

    with pytest.raises(DBAPIError) as error:
        async with database.user_transaction(user_a) as session:
            await session.execute(
                update(Course).where(Course.id == course_a).values(term_id=term_b)
            )

    assert (
        getattr(
            error.value.orig,
            "sqlstate",
            None,
        )
        == "23503"
    )

    async with database.user_transaction(user_a) as session:
        course = await session.get(Course, course_a)

        assert course is not None
        assert course.term_id == term_a
        assert course.version == 1


@pytest.mark.parametrize(
    "identity",
    [
        None,
        "",
        "not-a-valid-uuid",
    ],
    ids=["missing", "empty", "malformed"],
)
async def test_course_db_invalid_identity(
    raw_engine: AsyncEngine,
    profiles: tuple[UUID, UUID],
    term_ids: tuple[UUID, UUID],
    course_security_ids: tuple[UUID, UUID],
    identity: str | None,
) -> None:
    user_a, _ = profiles
    term_a, _ = term_ids
    course_a, _ = course_security_ids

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

        visible_ids = (await connection.scalars(select(Course.id))).all()

        assert visible_ids == []

        updated_id = await connection.scalar(
            update(Course)
            .where(Course.id == course_a)
            .values(title="Unauthorized modification")
            .returning(Course.id)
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

            await connection.execute(
                insert(Course).values(
                    **course_values(
                        user_a,
                        term_a,
                        code="CS 429",
                    )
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


async def test_course_db_physical_delete_denied(
    database: Database,
    profiles: tuple[UUID, UUID],
    course_security_ids: tuple[UUID, UUID],
) -> None:
    user_a, _ = profiles
    course_a, _ = course_security_ids

    with pytest.raises(DBAPIError) as error:
        async with database.user_transaction(user_a) as session:
            await session.execute(
                delete(Course).where(
                    Course.id == course_a,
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

    async with database.user_transaction(user_a) as session:
        course = await session.get(Course, course_a)

        assert course is not None
        assert course.deleted_at is None
        assert course.archived_at is None
        assert course.version == 1


async def test_course_db_data_api_roles_denied(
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
                    WHERE pg_catalog.has_table_privilege(
                        role_name::name,
                        'public.courses',
                        privilege
                    )
                )
                """
            )
        )

        assert restricted_access is True


async def test_course_db_runtime_security_configuration(
    raw_engine: AsyncEngine,
) -> None:
    async with raw_engine.begin() as connection:
        security = (
            (
                await connection.execute(
                    text(
                        """
                    SELECT
                        relrowsecurity,
                        relforcerowsecurity,
                        pg_catalog.pg_get_userbyid(relowner)
                            AS owner,
                        pg_catalog.has_table_privilege(
                            'semquill_app',
                            'public.courses',
                            'SELECT'
                        ) AS can_select,
                        pg_catalog.has_table_privilege(
                            'semquill_app',
                            'public.courses',
                            'INSERT'
                        ) AS can_insert,
                        pg_catalog.has_table_privilege(
                            'semquill_app',
                            'public.courses',
                            'UPDATE'
                        ) AS can_update,
                        pg_catalog.has_table_privilege(
                            'semquill_app',
                            'public.courses',
                            'DELETE'
                        ) AS can_delete,
                        pg_catalog.has_table_privilege(
                            'semquill_app',
                            'public.courses',
                            'TRUNCATE'
                        ) AS can_truncate
                    FROM pg_catalog.pg_class
                    WHERE oid = 'public.courses'::regclass
                    """
                    )
                )
            )
            .mappings()
            .one()
        )

        assert security["relrowsecurity"] is True
        assert security["relforcerowsecurity"] is True
        assert security["owner"] == "semquill_migrator"

        assert security["can_select"] is True
        assert security["can_insert"] is True
        assert security["can_update"] is True

        assert security["can_delete"] is False
        assert security["can_truncate"] is False


@pytest.mark.parametrize(
    "rollback",
    [False, True],
    ids=["commit", "rollback"],
)
async def test_course_db_pooled_identity_isolation(
    raw_engine: AsyncEngine,
    profiles: tuple[UUID, UUID],
    course_security_ids: tuple[UUID, UUID],
    rollback: bool,
) -> None:
    user_a, user_b = profiles
    course_a, course_b = course_security_ids

    async with raw_engine.begin() as connection:
        first_pid = await connection.scalar(text("SELECT pg_catalog.pg_backend_pid()"))

        await connection.execute(
            text(
                """
                SELECT pg_catalog.set_config(
                    'app.user_id',
                    :user_id,
                    true
                )
                """
            ),
            {"user_id": str(user_a)},
        )

        visible_ids = (await connection.scalars(select(Course.id))).all()

        assert visible_ids == [course_a]

        if rollback:
            await connection.rollback()

    async with raw_engine.begin() as connection:
        second_pid = await connection.scalar(text("SELECT pg_catalog.pg_backend_pid()"))

        assert first_pid == second_pid

        previous_identity = await connection.scalar(
            text("SELECT public.semquill_current_user_id()")
        )

        assert previous_identity is None

        visible_ids = (await connection.scalars(select(Course.id))).all()

        assert visible_ids == []

        await connection.execute(
            text(
                """
                SELECT pg_catalog.set_config(
                    'app.user_id',
                    :user_id,
                    true
                )
                """
            ),
            {"user_id": str(user_b)},
        )

        visible_ids = (await connection.scalars(select(Course.id))).all()

        assert visible_ids == [course_b]


async def create_live_course(
    client: httpx.AsyncClient,
    token: str,
    *,
    term_id: str,
    code: str = "CS 373",
    title: str = "Software Engineering",
) -> httpx.Response:
    """Create a course through the real authenticated API."""
    response = await client.post(
        "/api/v1/courses",
        headers={
            "Authorization": f"Bearer {token}",
        },
        json={
            "term_id": term_id,
            "code": code,
            "title": title,
        },
    )

    assert response.status_code == 201

    return response


@pytest.mark.usefixtures("course_concurrency_database")
async def test_live_course_lifecycle(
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

    term = await create_live_term(
        live_profile_client,
        token_a,
    )

    term_id = term.json()["id"]

    payload = {
        "term_id": term_id,
        "code": "  CS 373  ",
        "title": "Software Engineering",
        "color": "#bf5700",
        "credit_hours": 3.0,
    }

    created = await live_profile_client.post(
        "/api/v1/courses",
        headers=headers,
        json=payload,
    )

    assert created.status_code == 201
    assert created.headers["ETag"] == '"1"'
    assert created.headers["Cache-Control"] == "no-store"

    course = created.json()
    course_id = UUID(course["id"])
    course_url = created.headers["Location"]

    assert course_url == f"/api/v1/courses/{course_id}"

    assert course["term_id"] == term_id
    assert course["code"] == "CS 373"
    assert course["color"] == "#BF5700"
    assert course["credit_hours"] == "3.0"
    assert course["missing_policy"] == "inherit"
    assert course["version"] == 1
    assert course["archived_at"] is None

    # Retrieve the newly created course.
    retrieved = await live_profile_client.get(
        course_url,
        headers=headers,
    )

    assert retrieved.status_code == 200
    assert retrieved.json() == course
    assert retrieved.headers["ETag"] == '"1"'

    # A matching ETag returns no representation.
    cached = await live_profile_client.get(
        course_url,
        headers={
            **headers,
            "If-None-Match": '"1"',
        },
    )

    assert cached.status_code == 304
    assert cached.content == b""

    # Code uniqueness is case-insensitive.
    duplicate_payload = {
        **payload,
        "code": "cs 373",
    }

    duplicate = await live_profile_client.post(
        "/api/v1/courses",
        headers=headers,
        json=duplicate_payload,
    )

    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "course_code_conflict"

    # Update the course with a valid version precondition.
    updated = await live_profile_client.patch(
        course_url,
        headers={
            **headers,
            "If-Match": '"1"',
        },
        json={
            "instructor": "Professor Smith",
            "missing_policy": "exclude",
        },
    )

    assert updated.status_code == 200
    assert updated.headers["ETag"] == '"2"'
    assert updated.json()["version"] == 2
    assert updated.json()["instructor"] == "Professor Smith"
    assert updated.json()["missing_policy"] == "exclude"

    # A stale version cannot overwrite the update.
    stale = await live_profile_client.patch(
        course_url,
        headers={
            **headers,
            "If-Match": '"1"',
        },
        json={"title": "Stale update"},
    )

    assert stale.status_code == 412
    assert stale.json()["code"] == "precondition_failed"

    unchanged = await live_profile_client.get(
        course_url,
        headers=headers,
    )

    assert unchanged.json() == updated.json()

    # A previously cached version is now stale.
    revalidated = await live_profile_client.get(
        course_url,
        headers={
            **headers,
            "If-None-Match": '"1"',
        },
    )

    assert revalidated.status_code == 200
    assert revalidated.headers["ETag"] == '"2"'

    # Default DELETE archives the course.
    archived = await live_profile_client.delete(
        course_url,
        headers={
            **headers,
            "If-Match": '"2"',
        },
    )

    assert archived.status_code == 204

    archived_get = await live_profile_client.get(
        course_url,
        headers=headers,
    )

    assert archived_get.status_code == 200
    assert archived_get.json()["archived_at"] is not None
    assert archived_get.json()["version"] == 3
    assert archived_get.headers["ETag"] == '"3"'

    # Repeated archive is a no-op.
    repeated = await live_profile_client.delete(
        course_url,
        headers={
            **headers,
            "If-Match": '"3"',
        },
    )

    assert repeated.status_code == 204

    still_archived = await live_profile_client.get(
        course_url,
        headers=headers,
    )

    assert still_archived.json() == archived_get.json()

    # Archived courses disappear from the active listing.
    active_list = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers,
        params={"term_id": term_id},
    )

    assert active_list.status_code == 200
    assert active_list.json()["data"] == []

    archived_list = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers,
        params={
            "term_id": term_id,
            "archived": "true",
        },
    )

    assert archived_list.status_code == 200

    assert [item["id"] for item in archived_list.json()["data"]] == [str(course_id)]

    # Archiving does not release the course code.
    reserved = await live_profile_client.post(
        "/api/v1/courses",
        headers=headers,
        json=duplicate_payload,
    )

    assert reserved.status_code == 409
    assert reserved.json()["code"] == "course_code_conflict"

    # Restore the archived course.
    restored = await live_profile_client.patch(
        course_url,
        headers={
            **headers,
            "If-Match": '"3"',
        },
        json={"archived": False},
    )

    assert restored.status_code == 200
    assert restored.json()["archived_at"] is None
    assert restored.json()["version"] == 4
    assert restored.headers["ETag"] == '"4"'

    # A stale logical deletion must fail.
    stale_delete = await live_profile_client.delete(
        course_url,
        headers={
            **headers,
            "If-Match": '"3"',
        },
        params={"hard": "true"},
    )

    assert stale_delete.status_code == 412

    # Perform logical deletion.
    deleted = await live_profile_client.delete(
        course_url,
        headers={
            **headers,
            "If-Match": '"4"',
        },
        params={"hard": "true"},
    )

    assert deleted.status_code == 204
    assert deleted.content == b""

    missing = await live_profile_client.get(
        course_url,
        headers=headers,
    )

    assert missing.status_code == 404

    # Logically deleted courses are absent from both listings.
    for archived_filter in ("false", "true"):
        result = await live_profile_client.get(
            "/api/v1/courses",
            headers=headers,
            params={
                "term_id": term_id,
                "archived": archived_filter,
            },
        )

        assert result.status_code == 200
        assert result.json()["data"] == []

    # Logical deletion releases the reserved code.
    replacement = await live_profile_client.post(
        "/api/v1/courses",
        headers=headers,
        json=duplicate_payload,
    )

    assert replacement.status_code == 201
    assert replacement.json()["id"] != str(course_id)
    assert replacement.json()["version"] == 1

    # Confirm that the original database row still exists.
    async with database.user_transaction(user_a) as session:
        stored = await session.get(Course, course_id)

        assert stored is not None
        assert stored.deleted_at is not None
        assert stored.version == 5


@pytest.mark.usefixtures("course_concurrency_database")
async def test_live_course_cross_user_isolation(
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

    term_a = await create_live_term(
        live_profile_client,
        token_a,
        name="User A Term",
    )

    term_b = await create_live_term(
        live_profile_client,
        token_b,
        name="User B Term",
    )

    term_a_id = term_a.json()["id"]
    term_b_id = term_b.json()["id"]

    created_a = await create_live_course(
        live_profile_client,
        token_a,
        term_id=term_a_id,
        code="CS 373",
    )

    created_b = await create_live_course(
        live_profile_client,
        token_b,
        term_id=term_b_id,
        code="CS 373",
    )

    course_a_url = created_a.headers["Location"]
    course_b_url = created_b.headers["Location"]

    # The same code can exist under different owners.
    assert created_a.json()["id"] != created_b.json()["id"]

    # User A cannot read, update, or delete User B's course.
    for method in ("GET", "PATCH", "DELETE"):
        response = await live_profile_client.request(
            method,
            course_b_url,
            headers={
                **headers_a,
                "If-None-Match": "*",
            },
            json=({"title": "Unauthorized update"} if method == "PATCH" else None),
            params=({"hard": "true"} if method == "DELETE" else None),
        )

        assert response.status_code == 404
        assert response.json()["code"] == "not_found"

    # The same restriction applies in the opposite direction.
    reverse = await live_profile_client.get(
        course_a_url,
        headers=headers_b,
    )

    assert reverse.status_code == 404

    # A user cannot create a course in another user's term.
    foreign_create = await live_profile_client.post(
        "/api/v1/courses",
        headers=headers_a,
        json={
            "term_id": term_b_id,
            "code": "CS 429",
            "title": "Computer Organization",
        },
    )

    assert foreign_create.status_code == 404

    # A user cannot move a course into another user's term.
    foreign_move = await live_profile_client.patch(
        course_a_url,
        headers={
            **headers_a,
            "If-Match": '"1"',
        },
        json={"term_id": term_b_id},
    )

    assert foreign_move.status_code == 404

    # Foreign term filters must not expose another user's courses.
    foreign_list = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers_a,
        params={"term_id": term_b_id},
    )

    assert foreign_list.status_code == 404

    # Global listing exposes only owned courses.
    list_a = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers_a,
    )

    list_b = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers_b,
    )

    assert list_a.status_code == 200
    assert list_b.status_code == 200

    assert list_a.json()["data"] == [created_a.json()]
    assert list_b.json()["data"] == [created_b.json()]

    # Both original courses remain unchanged.
    unchanged_a = await live_profile_client.get(
        course_a_url,
        headers=headers_a,
    )

    unchanged_b = await live_profile_client.get(
        course_b_url,
        headers=headers_b,
    )

    assert unchanged_a.status_code == 200
    assert unchanged_b.status_code == 200

    assert unchanged_a.json() == created_a.json()
    assert unchanged_b.json() == created_b.json()


@pytest.mark.usefixtures("course_concurrency_database")
async def test_live_course_movement(
    live_profile_client: httpx.AsyncClient,
    live_profile_tokens: tuple[str, str],
) -> None:
    token_a, _ = live_profile_tokens

    headers = {
        "Authorization": f"Bearer {token_a}",
    }

    source = await create_live_term(
        live_profile_client,
        token_a,
        name="Source Term",
    )

    destination = await create_live_term(
        live_profile_client,
        token_a,
        name="Destination Term",
    )

    archived_term = await create_live_term(
        live_profile_client,
        token_a,
        name="Archived Term",
    )

    source_id = source.json()["id"]
    destination_id = destination.json()["id"]
    archived_term_id = archived_term.json()["id"]

    moving = await create_live_course(
        live_profile_client,
        token_a,
        term_id=source_id,
    )

    conflicting = await create_live_course(
        live_profile_client,
        token_a,
        term_id=destination_id,
        code="cs 373",
    )

    moving_url = moving.headers["Location"]
    conflicting_url = conflicting.headers["Location"]

    # Archive the third term.
    archived = await live_profile_client.delete(
        archived_term.headers["Location"],
        headers={
            **headers,
            "If-Match": '"1"',
        },
    )

    assert archived.status_code == 204

    # Creating a course in the archived term is forbidden.
    archived_create = await live_profile_client.post(
        "/api/v1/courses",
        headers=headers,
        json={
            "term_id": archived_term_id,
            "code": "CS 429",
            "title": "Computer Organization",
        },
    )

    assert archived_create.status_code == 409
    assert archived_create.json()["code"] == "course_term_archived"

    # Moving into an archived term is also forbidden.
    archived_move = await live_profile_client.patch(
        moving_url,
        headers={
            **headers,
            "If-Match": '"1"',
        },
        json={"term_id": archived_term_id},
    )

    assert archived_move.status_code == 409
    assert archived_move.json()["code"] == "course_term_archived"

    # The destination already reserves this code.
    conflict = await live_profile_client.patch(
        moving_url,
        headers={
            **headers,
            "If-Match": '"1"',
        },
        json={"term_id": destination_id},
    )

    assert conflict.status_code == 409
    assert conflict.json()["code"] == "course_code_conflict"

    # Archiving the conflicting course does not release its code.
    archived_conflict = await live_profile_client.delete(
        conflicting_url,
        headers={
            **headers,
            "If-Match": '"1"',
        },
    )

    assert archived_conflict.status_code == 204

    still_reserved = await live_profile_client.patch(
        moving_url,
        headers={
            **headers,
            "If-Match": '"1"',
        },
        json={"term_id": destination_id},
    )

    assert still_reserved.status_code == 409
    assert still_reserved.json()["code"] == "course_code_conflict"

    unchanged = await live_profile_client.get(
        moving_url,
        headers=headers,
    )

    assert unchanged.json() == moving.json()

    # Logical deletion releases the destination code.
    removed = await live_profile_client.delete(
        conflicting_url,
        headers={
            **headers,
            "If-Match": '"2"',
        },
        params={"hard": "true"},
    )

    assert removed.status_code == 204

    # The move can now succeed.
    moved = await live_profile_client.patch(
        moving_url,
        headers={
            **headers,
            "If-Match": '"1"',
        },
        json={"term_id": destination_id},
    )

    assert moved.status_code == 200
    assert moved.headers["ETag"] == '"2"'

    assert moved.json()["id"] == moving.json()["id"]
    assert moved.json()["term_id"] == destination_id
    assert moved.json()["version"] == 2
    assert moved.json()["created_at"] == moving.json()["created_at"]

    source_list = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers,
        params={"term_id": source_id},
    )

    destination_list = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers,
        params={"term_id": destination_id},
    )

    assert source_list.status_code == 200
    assert source_list.json()["data"] == []

    assert destination_list.status_code == 200
    assert destination_list.json()["data"] == [moved.json()]

    # Moving the course releases the reservation in its source term.
    replacement = await create_live_course(
        live_profile_client,
        token_a,
        term_id=source_id,
        code="CS 373",
    )

    assert replacement.json()["id"] != moving.json()["id"]


@pytest.mark.usefixtures("course_concurrency_database")
async def test_live_course_pagination(
    live_profile_client: httpx.AsyncClient,
    live_profile_tokens: tuple[str, str],
) -> None:
    token_a, token_b = live_profile_tokens

    headers = {
        "Authorization": f"Bearer {token_a}",
    }

    term = await create_live_term(
        live_profile_client,
        token_a,
        name="Pagination Term",
    )

    other_term = await create_live_term(
        live_profile_client,
        token_a,
        name="Another Term",
    )

    foreign_term = await create_live_term(
        live_profile_client,
        token_b,
        name="Foreign Term",
    )

    term_id = term.json()["id"]
    other_term_id = other_term.json()["id"]

    expected_ids: set[str] = set()

    for index in range(5):
        created = await create_live_course(
            live_profile_client,
            token_a,
            term_id=term_id,
            code=f"CS {300 + index}",
            title=f"Course {index}",
        )

        expected_ids.add(created.json()["id"])

    # Owned course outside the selected term.
    await create_live_course(
        live_profile_client,
        token_a,
        term_id=other_term_id,
    )

    # Course belonging to another user.
    await create_live_course(
        live_profile_client,
        token_b,
        term_id=foreign_term.json()["id"],
    )

    collected_ids: list[str] = []
    page_sizes: list[int] = []

    first_cursor: str | None = None
    cursor: str | None = None

    for _ in range(3):
        params: dict[str, str | int] = {
            "term_id": term_id,
            "limit": 2,
        }

        if cursor is not None:
            params["cursor"] = cursor

        page = await live_profile_client.get(
            "/api/v1/courses",
            headers=headers,
            params=params,
        )

        assert page.status_code == 200

        body = page.json()

        page_sizes.append(len(body["data"]))

        collected_ids.extend(course["id"] for course in body["data"])

        assert all(course["term_id"] == term_id for course in body["data"])

        cursor = body["next_cursor"]

        if first_cursor is None:
            assert isinstance(cursor, str)

            first_cursor = cursor

        if cursor is None:
            break

    assert page_sizes == [2, 2, 1]
    assert len(collected_ids) == 5
    assert len(set(collected_ids)) == 5
    assert set(collected_ids) == expected_ids
    assert cursor is None

    assert first_cursor is not None

    # A cursor cannot be reused with a different archive filter.
    wrong_archive_filter = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers,
        params={
            "term_id": term_id,
            "archived": "true",
            "cursor": first_cursor,
        },
    )

    assert wrong_archive_filter.status_code == 400
    assert wrong_archive_filter.json()["code"] == "bad_request"

    # A cursor cannot be reused for a different term.
    wrong_term_filter = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers,
        params={
            "term_id": other_term_id,
            "cursor": first_cursor,
        },
    )

    assert wrong_term_filter.status_code == 400

    # Nor can a term-scoped cursor become a global cursor.
    wrong_scope = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers,
        params={"cursor": first_cursor},
    )

    assert wrong_scope.status_code == 400

    # Malformed cursors are rejected.
    malformed = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers,
        params={
            "term_id": term_id,
            "cursor": "invalid-cursor",
        },
    )

    assert malformed.status_code == 400


@pytest.mark.usefixtures("course_concurrency_database")
async def test_live_course_parent_lifecycle(
    live_profile_client: httpx.AsyncClient,
    live_profile_tokens: tuple[str, str],
) -> None:
    token_a, _ = live_profile_tokens

    headers = {
        "Authorization": f"Bearer {token_a}",
    }

    term = await create_live_term(
        live_profile_client,
        token_a,
    )

    term_id = term.json()["id"]
    term_url = term.headers["Location"]

    created = await create_live_course(
        live_profile_client,
        token_a,
        term_id=term_id,
    )

    course_url = created.headers["Location"]

    # A term containing a course cannot be logically deleted.
    blocked_delete = await live_profile_client.delete(
        term_url,
        headers={
            **headers,
            "If-Match": '"1"',
        },
        params={"hard": "true"},
    )

    assert blocked_delete.status_code == 409
    assert blocked_delete.json()["code"] == "term_has_courses"

    # Archiving the term remains allowed.
    archived_term = await live_profile_client.delete(
        term_url,
        headers={
            **headers,
            "If-Match": '"1"',
        },
    )

    assert archived_term.status_code == 204

    # Archiving a term does not modify its course.
    retrieved = await live_profile_client.get(
        course_url,
        headers=headers,
    )

    assert retrieved.status_code == 200
    assert retrieved.json() == created.json()

    # The global active listing excludes archived parent terms.
    global_list = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers,
    )

    assert global_list.status_code == 200
    assert global_list.json()["data"] == []

    # Explicitly selecting the archived parent remains supported.
    scoped_list = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers,
        params={"term_id": term_id},
    )

    assert scoped_list.status_code == 200
    assert scoped_list.json()["data"] == [created.json()]

    # Archived courses still prevent parent logical deletion.
    archived_course = await live_profile_client.delete(
        course_url,
        headers={
            **headers,
            "If-Match": '"1"',
        },
    )

    assert archived_course.status_code == 204

    still_blocked = await live_profile_client.delete(
        term_url,
        headers={
            **headers,
            "If-Match": '"2"',
        },
        params={"hard": "true"},
    )

    assert still_blocked.status_code == 409
    assert still_blocked.json()["code"] == "term_has_courses"

    # Logically delete the course.
    deleted_course = await live_profile_client.delete(
        course_url,
        headers={
            **headers,
            "If-Match": '"2"',
        },
        params={"hard": "true"},
    )

    assert deleted_course.status_code == 204

    # The parent term can now be logically deleted.
    deleted_term = await live_profile_client.delete(
        term_url,
        headers={
            **headers,
            "If-Match": '"2"',
        },
        params={"hard": "true"},
    )

    assert deleted_term.status_code == 204

    missing_term = await live_profile_client.get(
        term_url,
        headers=headers,
    )

    missing_course = await live_profile_client.get(
        course_url,
        headers=headers,
    )

    assert missing_term.status_code == 404
    assert missing_course.status_code == 404

    inaccessible_list = await live_profile_client.get(
        "/api/v1/courses",
        headers=headers,
        params={"term_id": term_id},
    )

    assert inaccessible_list.status_code == 404
