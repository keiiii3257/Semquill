import base64
import json
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest

from semquill.domain.term_pagination import (
    InvalidTermCursor,
    TermCursor,
    decode_term_cursor,
    encode_term_cursor,
)

TERM_ID = UUID("00000000-0000-4000-8000-000000000001")

CREATED_AT = datetime(
    2027,
    1,
    11,
    12,
    30,
    45,
    123456,
    tzinfo=UTC,
)


def encode_payload(payload: object) -> str:
    """Encode arbitrary payloads for negative test cases."""
    return (
        base64.urlsafe_b64encode(
            json.dumps(
                payload,
                separators=(",", ":"),
            ).encode("utf-8")
        )
        .decode("ascii")
        .rstrip("=")
    )


@pytest.mark.parametrize("archived", [False, True])
def test_term_cursor_round_trip(archived: bool) -> None:
    original = TermCursor(
        created_at=CREATED_AT,
        id=TERM_ID,
        archived=archived,
    )

    token = encode_term_cursor(original)

    decoded = decode_term_cursor(
        token,
        archived=archived,
    )

    assert decoded == original
    assert "=" not in token


def test_term_cursor_normalizes_timezone() -> None:
    original = TermCursor(
        created_at=CREATED_AT.astimezone(timezone(timedelta(hours=-6))),
        id=TERM_ID,
        archived=False,
    )

    decoded = decode_term_cursor(
        encode_term_cursor(original),
        archived=False,
    )

    assert decoded.created_at == CREATED_AT
    assert decoded.created_at.tzinfo is UTC


def test_term_cursor_rejects_naive_timestamp() -> None:
    cursor = TermCursor(
        created_at=datetime(2027, 1, 11),
        id=TERM_ID,
        archived=False,
    )

    with pytest.raises(ValueError):
        encode_term_cursor(cursor)


def test_term_cursor_rejects_archive_filter_mismatch() -> None:
    cursor = TermCursor(
        created_at=CREATED_AT,
        id=TERM_ID,
        archived=False,
    )

    with pytest.raises(InvalidTermCursor):
        decode_term_cursor(
            encode_term_cursor(cursor),
            archived=True,
        )


@pytest.mark.parametrize(
    "token",
    [
        "",
        "!",
        "a",
        "a" * 513,
        "not-json",
        "e30=",
    ],
)
def test_term_cursor_rejects_invalid_token(token: str) -> None:
    with pytest.raises(InvalidTermCursor):
        decode_term_cursor(
            token,
            archived=False,
        )


@pytest.mark.parametrize(
    "payload",
    [
        {},
        [],
        [1, CREATED_AT.isoformat()],
        [2, CREATED_AT.isoformat(), str(TERM_ID), False],
        [True, CREATED_AT.isoformat(), str(TERM_ID), False],
        [1, "invalid-date", str(TERM_ID), False],
        [1, "2027-01-11T12:00:00", str(TERM_ID), False],
        [1, CREATED_AT.isoformat(), "invalid-uuid", False],
        [1, CREATED_AT.isoformat(), str(TERM_ID), "false"],
    ],
)
def test_term_cursor_rejects_invalid_payload(
    payload: object,
) -> None:
    with pytest.raises(InvalidTermCursor):
        decode_term_cursor(
            encode_payload(payload),
            archived=False,
        )


def test_term_cursor_rejects_noncanonical_payload() -> None:
    token = encode_payload(
        [
            1,
            "2027-01-11T12:30:45.123456+00:00",
            str(TERM_ID).upper(),
            False,
        ]
    )

    # Our test UUID contains no letters, so use a timestamp
    # representation that differs from the canonical format.
    noncanonical_token = encode_payload(
        [
            1,
            "2027-01-11T12:30:45.123456Z",
            str(TERM_ID),
            False,
        ]
    )

    assert token != noncanonical_token

    with pytest.raises(InvalidTermCursor):
        decode_term_cursor(
            noncanonical_token,
            archived=False,
        )
