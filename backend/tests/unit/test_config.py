import pytest
from pydantic import ValidationError

from semquill.config import MigrationSettings, Settings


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
        "DATABASE_URL": (
            "postgresql+psycopg://semquill_app:test-password"
            "@127.0.0.1:54322/postgres?sslmode=disable"
        ),
        "DATABASE_MIGRATION_URL": (
            "postgresql+psycopg://semquill_migrator:test-password"
            "@127.0.0.1:54322/postgres?sslmode=disable"
        ),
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
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://semquill_app.projectref:test-password"
        "@pooler.example.com:6543/postgres?sslmode=verify-full",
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


def test_valid_database_configuration() -> None:
    settings = Settings()

    assert settings.database_url.get_secret_value().startswith(
        "postgresql+psycopg://semquill_app:"
    )

    assert "test-password" not in repr(settings)


@pytest.mark.parametrize(
    "url",
    [
        "not-a-url",
        ("sqlite:///test.db"),
        ("postgresql://semquill_app:password@localhost/postgres?sslmode=disable"),
        ("postgresql+psycopg://postgres:password@localhost/postgres?sslmode=disable"),
        (
            "postgresql+psycopg://semquill_migrator:password"
            "@localhost/postgres?sslmode=disable"
        ),
        ("postgresql+psycopg://semquill_app@localhost/postgres?sslmode=disable"),
        ("postgresql+psycopg://semquill_app:password@localhost/postgres"),
        (
            "postgresql+psycopg://semquill_app:password"
            "@db.example.com/postgres?sslmode=disable"
        ),
        (
            "postgresql+psycopg://semquill_app:password"
            "@localhost/postgres?sslmode=disable&user=postgres"
        ),
    ],
)
def test_invalid_database_configuration(
    monkeypatch: pytest.MonkeyPatch,
    url: str,
) -> None:
    monkeypatch.setenv("DATABASE_URL", url)

    with pytest.raises(ValidationError):
        Settings()


def test_missing_database_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL")

    with pytest.raises(ValidationError):
        Settings()


def test_valid_migration_configuration() -> None:
    settings = MigrationSettings()

    assert settings.database_migration_url.get_secret_value().startswith(
        "postgresql+psycopg://semquill_migrator:"
    )

    assert "test-password" not in repr(settings)


def test_migration_rejects_runtime_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "DATABASE_MIGRATION_URL",
        "postgresql+psycopg://semquill_app:password@localhost/postgres?sslmode=disable",
    )

    with pytest.raises(ValidationError):
        MigrationSettings()


def test_missing_migration_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_MIGRATION_URL")

    with pytest.raises(ValidationError):
        MigrationSettings()


def test_runtime_does_not_require_migration_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_MIGRATION_URL")

    settings = Settings()

    assert settings.database_url is not None
