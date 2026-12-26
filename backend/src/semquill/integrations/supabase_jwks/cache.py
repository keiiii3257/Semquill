import asyncio
import json
from collections.abc import Callable
from time import monotonic

import httpx
from jwt import PyJWK
from jwt.exceptions import PyJWTError

MAX_JWKS_BYTES = 65_536
MAX_JWKS_KEYS = 32
MAX_KEY_ID_LENGTH = 128


class JwksUnavailableError(Exception):
    """The trusted JWKS could not be retrieved or validated."""


class UnknownKeyError(Exception):
    """The requested signing key does not exist."""


def parse_jwks(document: object) -> dict[str, PyJWK]:
    if not isinstance(document, dict):
        raise JwksUnavailableError("Invalid JWKS response")

    entries = document.get("keys")

    if not isinstance(entries, list) or not entries or len(entries) > MAX_JWKS_KEYS:
        raise JwksUnavailableError("Invalid JWKS key collection")

    keys: dict[str, PyJWK] = {}

    for entry in entries:
        if not isinstance(entry, dict):
            raise JwksUnavailableError("Invalid JWK entry")

        if entry.get("kty") != "EC":
            continue

        if entry.get("crv") != "P-256":
            continue

        if entry.get("alg", "ES256") != "ES256":
            continue

        if entry.get("use", "sig") != "sig":
            continue

        key_ops = entry.get("key_ops")

        if key_ops is not None and (
            not isinstance(key_ops, list) or "verify" not in key_ops
        ):
            continue

        if "d" in entry:
            raise JwksUnavailableError("Unexpected private key material")

        kid = entry.get("kid")

        if not isinstance(kid, str) or not kid or len(kid) > MAX_KEY_ID_LENGTH:
            raise JwksUnavailableError("Invalid signing key ID")

        if kid in keys:
            raise JwksUnavailableError("Duplicate signing key ID")

        try:
            keys[kid] = PyJWK.from_dict(
                entry,
                algorithm="ES256",
            )
        except (PyJWTError, ValueError, TypeError, KeyError):
            raise JwksUnavailableError("Invalid public signing key") from None

    if not keys:
        raise JwksUnavailableError("No supported public signing keys")

    return keys


class JwksCache:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        url: str,
        ttl_seconds: int,
        refresh_cooldown_seconds: int,
        timeout_seconds: int,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._client = client
        self._url = url
        self._ttl_seconds = ttl_seconds
        self._refresh_cooldown_seconds = refresh_cooldown_seconds
        self._timeout_seconds = timeout_seconds
        self._clock = clock

        self._keys: dict[str, PyJWK] = {}
        self._expires_at = 0.0
        self._last_refresh_attempt: float | None = None
        self._last_refresh_failed = False

        self._lock = asyncio.Lock()

    async def _fetch_keys(self) -> dict[str, PyJWK]:
        body = bytearray()

        try:
            async with asyncio.timeout(self._timeout_seconds):
                async with self._client.stream(
                    "GET",
                    self._url,
                    follow_redirects=False,
                    timeout=self._timeout_seconds,
                    headers={
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                    },
                ) as response:
                    response.raise_for_status()

                    encoding = response.headers.get(
                        "content-encoding", "identity"
                    ).lower()

                    if encoding != "identity":
                        raise JwksUnavailableError("Unexpected JWKS content encoding")

                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > MAX_JWKS_BYTES:
                            raise JwksUnavailableError(
                                "JWKS response exceeds size limit"
                            )

                        body.extend(chunk)

            document = json.loads(body)

        except (
            httpx.HTTPError,
            TimeoutError,
            ValueError,
            RecursionError,
        ):
            raise JwksUnavailableError(
                "Unable to retrieve trusted signing keys"
            ) from None

        return parse_jwks(document)

    async def get_key(self, kid: str) -> PyJWK:
        if not kid or len(kid) > MAX_KEY_ID_LENGTH:
            raise UnknownKeyError("Invalid signing key ID")

        now = self._clock()

        if now < self._expires_at and kid in self._keys:
            return self._keys[kid]

        async with self._lock:
            now = self._clock()

            if now < self._expires_at and kid in self._keys:
                return self._keys[kid]

            if (
                self._last_refresh_attempt is not None
                and now - self._last_refresh_attempt < self._refresh_cooldown_seconds
            ):
                if self._last_refresh_failed or now >= self._expires_at:
                    raise JwksUnavailableError(
                        "Signing keys are temporarily unavailable"
                    )

                raise UnknownKeyError("Unknown signing key")

            self._last_refresh_attempt = now
            self._last_refresh_failed = True

            keys = await self._fetch_keys()

            self._keys = keys
            self._expires_at = self._clock() + self._ttl_seconds
            self._last_refresh_failed = False

            if kid not in self._keys:
                raise UnknownKeyError("Unknown signing key")

            return self._keys[kid]
