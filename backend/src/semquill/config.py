from typing import Literal, Self

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def validate_database_url(
    value: SecretStr,
    *,
    role: Literal["semquill_app", "semquill_migrator"],
    local_environment: bool,
) -> None:
    try:
        url = make_url(value.get_secret_value())
    except (ArgumentError, ValueError):
        raise ValueError("Invalid database connection URL") from None

    if url.drivername != "postgresql+psycopg":
        raise ValueError("Database URL must use the postgresql+psycopg driver")

    if not url.host or not url.database or not url.password:
        raise ValueError("Database URL must specify a host, database, and password")

    username = url.username or ""

    if role == "semquill_app":
        valid_role = username == role or (
            username.startswith(f"{role}.") and bool(username.removeprefix(f"{role}."))
        )
    else:
        valid_role = username == role

    if not valid_role:
        raise ValueError(f"Database URL must use the {role} role")

    if set(url.query) - {"sslmode", "sslrootcert"}:
        raise ValueError("Unsupported database connection parameters")

    if any(not isinstance(value, str) for value in url.query.values()):
        raise ValueError("Duplicate database connection parameters")

    local_connection = local_environment and url.host in {
        "localhost",
        "127.0.0.1",
        "host.docker.internal",
    }

    sslmode = url.query.get("sslmode")

    if local_connection:
        if sslmode not in {"disable", "verify-full"}:
            raise ValueError("Local database connections require an explicit SSL mode")
    elif sslmode != "verify-full":
        raise ValueError("Non-local database connections require sslmode=verify-full")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        env_ignore_empty=True,
    )

    app_env: Literal[
        "development",
        "test",
        "staging",
        "production",
    ]

    database_url: SecretStr

    supabase_url: AnyHttpUrl
    supabase_jwt_issuer: AnyHttpUrl
    supabase_jwt_audience: Literal["authenticated"]
    supabase_jwks_url: AnyHttpUrl

    supabase_jwks_cache_ttl_seconds: int = Field(
        default=300,
        ge=30,
        le=3600,
    )

    supabase_jwks_refresh_cooldown_seconds: int = Field(
        default=5,
        ge=1,
        le=30,
    )

    supabase_jwks_timeout_seconds: int = Field(
        default=5,
        ge=1,
        le=15,
    )

    supabase_jwt_leeway_seconds: int = Field(
        default=30,
        ge=0,
        le=60,
    )

    cors_allowed_origins: list[AnyHttpUrl] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_configuration(self) -> Self:
        local_environment = self.app_env in {"development", "test"}

        validate_database_url(
            self.database_url,
            role="semquill_app",
            local_environment=local_environment,
        )

        base_url = self.supabase_url

        if (
            base_url.path not in (None, "/")
            or base_url.username is not None
            or base_url.password is not None
            or base_url.query is not None
            or base_url.fragment is not None
        ):
            raise ValueError("SUPABASE_URL must be a base URL")

        if base_url.scheme != "https":
            if not local_environment or base_url.host not in {
                "localhost",
                "127.0.0.1",
            }:
                raise ValueError("SUPABASE_URL must use HTTPS")

        base = str(base_url).rstrip("/")
        expected_issuer = f"{base}/auth/v1"

        if str(self.supabase_jwt_issuer) != expected_issuer:
            raise ValueError("SUPABASE_JWT_ISSUER must match SUPABASE_URL")

        expected_jwks = f"{expected_issuer}/.well-known/jwks.json"

        local_docker_jwks = (
            local_environment
            and base == "http://127.0.0.1:54321"
            and str(self.supabase_jwks_url)
            == "http://host.docker.internal:54321/auth/v1/.well-known/jwks.json"
        )

        if str(self.supabase_jwks_url) != expected_jwks and not local_docker_jwks:
            raise ValueError("SUPABASE_JWKS_URL must match the trusted issuer")

        for origin in self.cors_allowed_origins:
            if (
                origin.path not in (None, "/")
                or origin.username is not None
                or origin.password is not None
                or origin.query is not None
                or origin.fragment is not None
            ):
                raise ValueError(
                    "CORS origins must contain only scheme, host, and port"
                )

            if not local_environment and origin.scheme != "https":
                raise ValueError(
                    "CORS origins must use HTTPS outside development and test"
                )

        return self

    @property
    def cors_origins(self) -> list[str]:
        return [str(origin).rstrip("/") for origin in self.cors_allowed_origins]


class MigrationSettings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        env_ignore_empty=True,
    )

    app_env: Literal[
        "development",
        "test",
        "staging",
        "production",
    ]

    database_migration_url: SecretStr

    @model_validator(mode="after")
    def validate_configuration(self) -> Self:
        validate_database_url(
            self.database_migration_url,
            role="semquill_migrator",
            local_environment=self.app_env
            in {
                "development",
                "test",
            },
        )

        return self
