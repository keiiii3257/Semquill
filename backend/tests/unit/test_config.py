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

    for name in (
        "SUPABASE_JWKS_CACHE_TTL_SECONDS",
        "SUPABASE_JWKS_REFRESH_COOLDOWN_SECONDS",
        "SUPABASE_JWKS_TIMEOUT_SECONDS",
        "SUPABASE_JWT_LEEWAY_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)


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


def test_authentication_configuration_defaults() -> None:
    settings = Settings()

    assert settings.supabase_jwks_cache_ttl_seconds == 300
    assert settings.supabase_jwks_refresh_cooldown_seconds == 5
    assert settings.supabase_jwks_timeout_seconds == 5
    assert settings.supabase_jwt_leeway_seconds == 30


def test_authentication_configuration_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUPABASE_JWKS_CACHE_TTL_SECONDS", "600")
    monkeypatch.setenv("SUPABASE_JWKS_REFRESH_COOLDOWN_SECONDS", "10")
    monkeypatch.setenv("SUPABASE_JWKS_TIMEOUT_SECONDS", "8")
    monkeypatch.setenv("SUPABASE_JWT_LEEWAY_SECONDS", "15")

    settings = Settings()

    assert settings.supabase_jwks_cache_ttl_seconds == 600
    assert settings.supabase_jwks_refresh_cooldown_seconds == 10
    assert settings.supabase_jwks_timeout_seconds == 8
    assert settings.supabase_jwt_leeway_seconds == 15


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SUPABASE_JWKS_CACHE_TTL_SECONDS", "0"),
        ("SUPABASE_JWKS_CACHE_TTL_SECONDS", "3601"),
        ("SUPABASE_JWKS_REFRESH_COOLDOWN_SECONDS", "0"),
        ("SUPABASE_JWKS_REFRESH_COOLDOWN_SECONDS", "31"),
        ("SUPABASE_JWKS_TIMEOUT_SECONDS", "0"),
        ("SUPABASE_JWKS_TIMEOUT_SECONDS", "16"),
        ("SUPABASE_JWT_LEEWAY_SECONDS", "-1"),
        ("SUPABASE_JWT_LEEWAY_SECONDS", "61"),
    ],
)
def test_invalid_authentication_configuration(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError):
        Settings()


def test_empty_optional_authentication_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUPABASE_JWKS_CACHE_TTL_SECONDS", "")

    settings = Settings()

    assert settings.supabase_jwks_cache_ttl_seconds == 300


def test_empty_required_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUPABASE_URL", "")

    with pytest.raises(ValidationError):
        Settings()
