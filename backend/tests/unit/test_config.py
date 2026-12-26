import pytest
from pydantic import ValidationError

from semquill.config import Settings


@pytest.fixture(autouse=True)
def configure_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    values = {
        "APP_ENV": "development",
        "SUPABASE_URL": "http://127.0.0.1:54321",
        "SUPABASE_JWT_ISSUER": "http://127.0.0.1:54321/auth/v1",
        "SUPABASE_JWT_AUDIENCE": "authenticated",
        "SUPABASE_JWKS_URL": (
            "http://host.docker.internal:54321/auth/v1/.well-known/jwks.json"
        ),
        "CORS_ALLOWED_ORIGINS": '["http://localhost:5173"]',
    }

    for name, value in values.items():
        monkeypatch.setenv(name, value)


def test_valid_development_configuration() -> None:
    settings = Settings()

    assert settings.app_env == "development"
    assert settings.supabase_jwt_audience == "authenticated"
    assert settings.cors_origins == ["http://localhost:5173"]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("APP_ENV", "invalid"),
        ("SUPABASE_URL", "not-a-url"),
        ("SUPABASE_JWT_AUDIENCE", "anonymous"),
        ("SUPABASE_JWT_ISSUER", "https://example.com/auth/v1"),
        ("SUPABASE_JWKS_URL", "https://example.com/jwks.json"),
        ("CORS_ALLOWED_ORIGINS", '["*"]'),
        ("CORS_ALLOWED_ORIGINS", "[]"),
        ("CORS_ALLOWED_ORIGINS", '["http://localhost:5173/login"]'),
        ("APP_ENV", "production"),
    ],
)
def test_invalid_configuration(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError):
        Settings()


def test_missing_required_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SUPABASE_URL")

    with pytest.raises(ValidationError):
        Settings()


def test_valid_production_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv(
        "SUPABASE_JWT_ISSUER",
        "https://example.supabase.co/auth/v1",
    )
    monkeypatch.setenv(
        "SUPABASE_JWKS_URL",
        "https://example.supabase.co/auth/v1/.well-known/jwks.json",
    )
    monkeypatch.setenv(
        "CORS_ALLOWED_ORIGINS",
        '["https://semquill.example.com"]',
    )

    settings = Settings()

    assert settings.app_env == "production"
