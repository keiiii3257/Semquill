import asyncio
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm

from semquill.integrations.supabase_jwks.cache import (
    JwksCache,
    JwksUnavailableError,
    UnknownKeyError,
    parse_jwks,
)

JWKS_URL = "https://example.supabase.co/auth/v1/.well-known/jwks.json"


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_public_jwk(kid: str) -> dict[str, Any]:
    private_key = ec.generate_private_key(ec.SECP256R1())

    jwk = ECAlgorithm.to_jwk(
        private_key.public_key(),
        as_dict=True,
    )

    jwk.update(
        {
            "kid": kid,
            "alg": "ES256",
            "use": "sig",
        }
    )

    return jwk


def make_cache(
    client: httpx.AsyncClient,
    clock: FakeClock,
) -> JwksCache:
    return JwksCache(
        client,
        url=JWKS_URL,
        ttl_seconds=300,
        refresh_cooldown_seconds=5,
        timeout_seconds=5,
        clock=clock,
    )


@pytest.mark.anyio
async def test_cached_key_avoids_network_requests() -> None:
    calls = 0
    jwk = make_public_jwk("key-1")

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls

        calls += 1

        assert str(request.url) == JWKS_URL

        return httpx.Response(200, json={"keys": [jwk]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        cache = make_cache(client, FakeClock())

        first = await cache.get_key("key-1")
        second = await cache.get_key("key-1")

    assert first is second
    assert calls == 1


@pytest.mark.anyio
async def test_refresh_after_cache_expiration() -> None:
    calls = 0
    clock = FakeClock()
    jwk = make_public_jwk("key-1")

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1

        return httpx.Response(200, json={"keys": [jwk]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        cache = make_cache(client, clock)

        await cache.get_key("key-1")

        clock.advance(301)

        await cache.get_key("key-1")

    assert calls == 2


@pytest.mark.anyio
async def test_unknown_key_refresh_and_cooldown() -> None:
    calls = 0
    clock = FakeClock()

    first_key = make_public_jwk("key-1")
    rotated_key = make_public_jwk("key-2")

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1

        key = first_key if calls == 1 else rotated_key

        return httpx.Response(200, json={"keys": [key]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        cache = make_cache(client, clock)

        await cache.get_key("key-1")

        with pytest.raises(UnknownKeyError):
            await cache.get_key("unknown")

        assert calls == 1

        clock.advance(6)

        key = await cache.get_key("key-2")

        assert key.key_id == "key-2"
        assert calls == 2

        with pytest.raises(UnknownKeyError):
            await cache.get_key("key-1")


@pytest.mark.anyio
async def test_expired_cache_fails_closed() -> None:
    calls = 0
    clock = FakeClock()
    jwk = make_public_jwk("key-1")

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1

        if calls == 1:
            return httpx.Response(200, json={"keys": [jwk]})

        return httpx.Response(503)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        cache = make_cache(client, clock)

        await cache.get_key("key-1")

        clock.advance(301)

        with pytest.raises(JwksUnavailableError):
            await cache.get_key("key-1")

        with pytest.raises(JwksUnavailableError):
            await cache.get_key("key-1")

    assert calls == 2


@pytest.mark.anyio
async def test_concurrent_requests_share_refresh() -> None:
    calls = 0
    jwk = make_public_jwk("key-1")

    async def handler(
        request: httpx.Request,
    ) -> httpx.Response:
        nonlocal calls
        calls += 1

        await asyncio.sleep(0)

        return httpx.Response(200, json={"keys": [jwk]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        cache = make_cache(client, FakeClock())

        first, second = await asyncio.gather(
            cache.get_key("key-1"),
            cache.get_key("key-1"),
        )

    assert first is second
    assert calls == 1


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"keys": []},
        {"keys": [{"kty": "oct", "alg": "HS256"}]},
        {"keys": ["not-a-key"]},
    ],
)
def test_invalid_jwks(document: object) -> None:
    with pytest.raises(JwksUnavailableError):
        parse_jwks(document)


def test_duplicate_key_ids_are_rejected() -> None:
    jwk = make_public_jwk("duplicate-key")

    with pytest.raises(JwksUnavailableError):
        parse_jwks({"keys": [jwk, jwk]})


def test_private_key_material_is_rejected() -> None:
    jwk = make_public_jwk("key-1")
    jwk["d"] = "unexpected-private-key"

    with pytest.raises(JwksUnavailableError):
        parse_jwks({"keys": [jwk]})


@pytest.mark.anyio
async def test_jwks_redirect_is_rejected() -> None:
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))

        return httpx.Response(
            302,
            headers={"Location": "https://untrusted.example.com/jwks"},
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    ) as client:
        cache = make_cache(client, FakeClock())

        with pytest.raises(JwksUnavailableError):
            await cache.get_key("key-1")

    assert requested_urls == [JWKS_URL]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "content",
    [
        b"invalid-json",
        b"x" * 65_537,
    ],
)
async def test_invalid_jwks_network_response(
    content: bytes,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=content)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        cache = make_cache(client, FakeClock())

        with pytest.raises(JwksUnavailableError):
            await cache.get_key("key-1")


@pytest.mark.anyio
async def test_jwks_timeout_fails_closed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(
            "Simulated timeout",
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        cache = make_cache(client, FakeClock())

        with pytest.raises(JwksUnavailableError):
            await cache.get_key("key-1")
