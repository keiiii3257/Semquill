import re
from dataclasses import dataclass
from uuid import UUID

import jwt
from jwt.exceptions import PyJWTError

from semquill.integrations.supabase_jwks.cache import (
    MAX_KEY_ID_LENGTH,
    JwksCache,
    UnknownKeyError,
)

MAX_TOKEN_LENGTH = 16_384

TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


class JwtVerificationError(Exception):
    """The access token could not be authenticated."""


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    user_id: UUID


class JwtVerifier:
    def __init__(
        self,
        jwks_cache: JwksCache,
        *,
        issuer: str,
        audience: str,
        leeway_seconds: int,
    ) -> None:
        self._jwks_cache = jwks_cache
        self._issuer = issuer
        self._audience = audience
        self._leeway_seconds = leeway_seconds

    async def verify(self, token: str) -> AuthenticatedUser:
        if (
            not token
            or len(token) > MAX_TOKEN_LENGTH
            or TOKEN_PATTERN.fullmatch(token) is None
        ):
            raise JwtVerificationError("Invalid access token")

        try:
            header = jwt.get_unverified_header(token)
        except (PyJWTError, ValueError, TypeError, RecursionError):
            raise JwtVerificationError("Invalid access token") from None

        if header.get("alg") != "ES256":
            raise JwtVerificationError("Invalid access token")

        if any(
            name in header
            for name in (
                "jku",
                "jwk",
                "x5u",
                "x5c",
                "crit",
                "b64",
            )
        ):
            raise JwtVerificationError("Invalid access token")

        kid = header.get("kid")

        if not isinstance(kid, str) or not kid or len(kid) > MAX_KEY_ID_LENGTH:
            raise JwtVerificationError("Invalid access token")

        try:
            key = await self._jwks_cache.get_key(kid)
        except UnknownKeyError:
            raise JwtVerificationError("Invalid access token") from None

        try:
            claims = jwt.decode(
                token,
                key=key,
                algorithms=["ES256"],
                issuer=self._issuer,
                audience=self._audience,
                leeway=self._leeway_seconds,
                options={
                    "require": [
                        "iss",
                        "aud",
                        "exp",
                        "sub",
                        "role",
                    ],
                    "strict_aud": True,
                },
            )
        except (
            PyJWTError,
            ValueError,
            TypeError,
            OverflowError,
            RecursionError,
        ):
            raise JwtVerificationError("Invalid access token") from None

        if claims.get("role") != "authenticated":
            raise JwtVerificationError("Invalid access token")

        for claim_name in ("exp", "nbf", "iat"):
            if claim_name in claims and type(claims[claim_name]) is not int:
                raise JwtVerificationError("Invalid access token")

        subject = claims.get("sub")

        if not isinstance(subject, str):
            raise JwtVerificationError("Invalid access token")

        try:
            user_id = UUID(subject)
        except ValueError:
            raise JwtVerificationError("Invalid access token") from None

        return AuthenticatedUser(user_id=user_id)
