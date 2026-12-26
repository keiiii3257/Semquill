from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from semquill.api.health import router as health_router
from semquill.config import Settings


def create_app(settings: Settings | None = None) -> FastAPI:
    if settings is None:
        settings = Settings()

    app = FastAPI(
        title="Semquill API",
        description="API for the Semquill academic planning platform.",
        version="0.1.0.dev0",
    )

    app.state.settings = settings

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

    app.include_router(health_router)

    return app
