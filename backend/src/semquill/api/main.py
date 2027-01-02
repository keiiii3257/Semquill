import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from semquill.api.courses import router as courses_router
from semquill.api.deps import create_lifespan
from semquill.api.errors import register_error_handlers
from semquill.api.health import router as health_router
from semquill.api.middleware import (
    RequestIdMiddleware,
    UnhandledErrorMiddleware,
)
from semquill.api.openapi import SemquillAPI
from semquill.api.profile import router as profile_router
from semquill.api.terms import router as terms_router
from semquill.config import Settings


def create_app(
    settings: Settings | None = None,
    *,
    jwks_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    if settings is None:
        settings = Settings()

    app = SemquillAPI(
        title="Semquill API",
        description="API for the Semquill academic planning platform.",
        version="0.1.0.dev0",
        lifespan=create_lifespan(
            settings,
            transport=jwks_transport,
        ),
    )

    app.state.settings = settings

    app.add_middleware(UnhandledErrorMiddleware)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=[
            "GET",
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
            "OPTIONS",
        ],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Request-ID",
            "If-Match",
            "If-None-Match",
            "Idempotency-Key",
        ],
        expose_headers=[
            "X-Request-ID",
            "ETag",
            "Location",
            "Retry-After",
        ],
    )

    app.add_middleware(RequestIdMiddleware)

    register_error_handlers(app)

    app.include_router(health_router)

    app.include_router(
        profile_router,
        prefix="/api/v1",
    )

    app.include_router(
        terms_router,
        prefix="/api/v1",
    )

    app.include_router(
        courses_router,
        prefix="/api/v1",
    )

    return app
