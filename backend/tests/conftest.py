import pytest
from fastapi import FastAPI

from semquill.api.main import create_app
from semquill.config import Settings


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def settings() -> Settings:
    settings = Settings(
        app_env="test",
        supabase_url="http://127.0.0.1:54321",
        supabase_jwt_issuer="http://127.0.0.1:54321/auth/v1",
        supabase_jwt_audience="authenticated",
        supabase_jwks_url=("http://127.0.0.1:54321/auth/v1/.well-known/jwks.json"),
        cors_allowed_origins=["http://localhost:5173"],
        database_url=(
            "postgresql+psycopg://semquill_app:test-password"
            "@127.0.0.1:54322/postgres?sslmode=disable"
        ),
    )

    return settings


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)
