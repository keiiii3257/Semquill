from collections.abc import AsyncIterator
from time import time
from typing import Any
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm

from semquill.integrations.supabase_jwks.cache import JwksCache
from semquill.integrations.supabase_jwks.verifier import (
    JwtVerificationError,
    JwtVerifier,
)

ISSUER = "https://example.supabase.co/auth/v1"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
KEY_ID = "test-signing-key"


@pytest.fixture
def signing_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture
def claims() -> dict[str, Any]:
    return {
        "iss": ISSUER,
        "aud": "authenticated",
        "sub": str(uuid4()),
        "role": "authenticated",
        "exp": int(time()) + 600,
    }


@pytest.fixture
def jwks_requests() -> list[str]:
    return []


@pytest.fixture
async def verifier(
    signing_key: ec.EllipticCurvePrivateKey,
    jwks_requests: list[str],
) -> AsyncIterator[JwtVerifier]:
    jwk = ECAlgorithm.to_jwk(
        signing_key.public_key(),
        as_dict=True,
    )

    jwk.update(
        {
            "kid": KEY_ID,
            "alg": "ES256",
            "use": "sig",
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        jwks_requests.append(str(request.url))
        return httpx.Response(200, json={"keys": [jwk]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        cache = JwksCache(
            client,
            url=JWKS_URL,
            ttl_seconds=300,
            refresh_cooldown_seconds=5,
            timeout_seconds=5,
        )

        yield JwtVerifier(
            cache,
            issuer=ISSUER,
            audience="authenticated",
            leeway_seconds=30,
        )


def encode_token(
    claims: dict[str, Any],
    signing_key: ec.EllipticCurvePrivateKey,
    kid: str = KEY_ID,
) -> str:
    return jwt.encode(
        claims,
        signing_key,
        algorithm="ES256",
        headers={"kid": kid},
    )


@pytest.mark.anyio
async def test_valid_token(
    verifier: JwtVerifier,
    signing_key: ec.EllipticCurvePrivateKey,
    claims: dict[str, Any],
) -> None:
    token = encode_token(claims, signing_key)

    user = await verifier.verify(token)

    assert user.user_id == UUID(claims["sub"])


@pytest.mark.anyio
async def test_forged_signature(
    verifier: JwtVerifier,
    claims: dict[str, Any],
) -> None:
    attacker_key = ec.generate_private_key(ec.SECP256R1())

    token = encode_token(claims, attacker_key)

    with pytest.raises(JwtVerificationError):
        await verifier.verify(token)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "claim_name",
    ["iss", "aud", "exp", "sub", "role"],
)
async def test_missing_required_claim(
    verifier: JwtVerifier,
    signing_key: ec.EllipticCurvePrivateKey,
    claims: dict[str, Any],
    claim_name: str,
) -> None:
    del claims[claim_name]

    token = encode_token(claims, signing_key)

    with pytest.raises(JwtVerificationError):
        await verifier.verify(token)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("claim_name", "value"),
    [
        ("iss", "https://untrusted.example.com"),
        ("aud", "anonymous"),
        ("aud", ["authenticated", "another-audience"]),
        ("sub", "not-a-uuid"),
        ("role", "service_role"),
        ("exp", 0),
        ("exp", "4102444800"),
        ("nbf", 4102444800),
        ("iat", 4102444800),
    ],
)
async def test_invalid_claim(
    verifier: JwtVerifier,
    signing_key: ec.EllipticCurvePrivateKey,
    claims: dict[str, Any],
    claim_name: str,
    value: Any,
) -> None:
    claims[claim_name] = value

    token = encode_token(claims, signing_key)

    with pytest.raises(JwtVerificationError):
        await verifier.verify(token)


@pytest.mark.anyio
async def test_hs256_token_rejected(
    verifier: JwtVerifier,
    claims: dict[str, Any],
    jwks_requests: list[str],
) -> None:
    token = jwt.encode(
        claims,
        "test-only-symmetric-signing-key-123456789",
        algorithm="HS256",
        headers={"kid": KEY_ID},
    )

    with pytest.raises(JwtVerificationError):
        await verifier.verify(token)

    assert jwks_requests == []


@pytest.mark.anyio
async def test_unsigned_token_rejected(
    verifier: JwtVerifier,
    claims: dict[str, Any],
    jwks_requests: list[str],
) -> None:
    token = jwt.encode(
        claims,
        key="",
        algorithm="none",
        headers={"kid": KEY_ID},
    )

    with pytest.raises(JwtVerificationError):
        await verifier.verify(token)

    assert jwks_requests == []


@pytest.mark.anyio
async def test_unknown_key_id_rejected(
    verifier: JwtVerifier,
    signing_key: ec.EllipticCurvePrivateKey,
    claims: dict[str, Any],
) -> None:
    token = encode_token(
        claims,
        signing_key,
        kid="unknown-key",
    )

    with pytest.raises(JwtVerificationError):
        await verifier.verify(token)


@pytest.mark.anyio
async def test_untrusted_jwks_url_rejected(
    verifier: JwtVerifier,
    signing_key: ec.EllipticCurvePrivateKey,
    claims: dict[str, Any],
    jwks_requests: list[str],
) -> None:
    token = jwt.encode(
        claims,
        signing_key,
        algorithm="ES256",
        headers={
            "kid": KEY_ID,
            "jku": "https://untrusted.example.com/jwks",
        },
    )

    with pytest.raises(JwtVerificationError):
        await verifier.verify(token)

    assert jwks_requests == []
