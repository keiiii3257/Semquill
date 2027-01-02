from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Annotated, cast

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from semquill.application.course_service import CourseService
from semquill.application.profile_service import ProfileService
from semquill.application.term_service import TermService
from semquill.config import Settings
from semquill.db.session import Database
from semquill.integrations.supabase_jwks.cache import (
    JwksCache,
    JwksUnavailableError,
)
from semquill.integrations.supabase_jwks.verifier import (
    AuthenticatedUser,
    JwtVerificationError,
    JwtVerifier,
)

bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="SupabaseBearer",
    bearerFormat="JWT",
)


def create_lifespan(
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with httpx.AsyncClient(
            timeout=settings.supabase_jwks_timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        ) as client:
            cache = JwksCache(
                client,
                url=str(settings.supabase_jwks_url),
                ttl_seconds=settings.supabase_jwks_cache_ttl_seconds,
                refresh_cooldown_seconds=(
                    settings.supabase_jwks_refresh_cooldown_seconds
                ),
                timeout_seconds=settings.supabase_jwks_timeout_seconds,
            )

            app.state.jwt_verifier = JwtVerifier(
                cache,
                issuer=str(settings.supabase_jwt_issuer),
                audience=settings.supabase_jwt_audience,
                leeway_seconds=settings.supabase_jwt_leeway_seconds,
            )

            database = Database(settings)
            app.state.database = database

            try:
                yield
            finally:
                try:
                    await database.close()
                finally:
                    del app.state.database
                    del app.state.jwt_verifier

    return lifespan


async def get_jwt_verifier(request: Request) -> JwtVerifier:
    verifier = getattr(
        request.app.state,
        "jwt_verifier",
        None,
    )

    if not isinstance(verifier, JwtVerifier):
        raise RuntimeError("JWT verifier is not initialized")

    return verifier


async def get_current_user(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Security(bearer_scheme),
    ],
    verifier: Annotated[
        JwtVerifier,
        Depends(get_jwt_verifier),
    ],
) -> AuthenticatedUser:
    authorization_headers = request.headers.getlist("Authorization")

    if len(authorization_headers) != 1 or credentials is None:
        raise HTTPException(
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        return await verifier.verify(credentials.credentials)

    except JwtVerificationError:
        raise HTTPException(
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        ) from None

    except JwksUnavailableError:
        settings = cast(Settings, request.app.state.settings)

        raise HTTPException(
            status_code=503,
            headers={
                "Retry-After": str(settings.supabase_jwks_refresh_cooldown_seconds)
            },
        ) from None


CurrentUser = Annotated[
    AuthenticatedUser,
    Depends(get_current_user),
]


async def get_database(request: Request) -> Database:
    database = getattr(
        request.app.state,
        "database",
        None,
    )

    if not isinstance(database, Database):
        raise RuntimeError("Database is not initialized")

    return database


async def get_database_readiness(
    database: Annotated[
        Database,
        Depends(get_database),
    ],
) -> Callable[[], Awaitable[bool]]:
    return database.is_ready


DatabaseReadiness = Annotated[
    Callable[[], Awaitable[bool]],
    Depends(get_database_readiness),
]


async def get_profile_service(
    database: Annotated[
        Database,
        Depends(get_database),
    ],
) -> ProfileService:
    """Provide the profile application service."""
    return ProfileService(database)


ProfileServiceDep = Annotated[
    ProfileService,
    Depends(get_profile_service),
]


async def get_term_service(
    database: Annotated[
        Database,
        Depends(get_database),
    ],
) -> TermService:
    """Provide the term application service."""
    return TermService(database)


TermServiceDep = Annotated[
    TermService,
    Depends(get_term_service),
]


async def get_course_service(
    database: Annotated[
        Database,
        Depends(get_database),
    ],
) -> CourseService:
    """Provide the course application service."""
    return CourseService(database)


CourseServiceDep = Annotated[
    CourseService,
    Depends(get_course_service),
]
