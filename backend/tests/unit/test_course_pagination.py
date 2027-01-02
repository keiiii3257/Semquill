import base64
import json
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest

from semquill.domain.course_pagination import (
    CourseCursor,
    InvalidCourseCursor,
    decode_course_cursor,
    encode_course_cursor,
)

COURSE_ID = UUID("aaaaaaaa-0000-4000-8000-000000000001")
TERM_ID = UUID("00000000-0000-4000-8000-000000000002")
OTHER_TERM_ID = UUID("00000000-0000-4000-8000-000000000003")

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
@pytest.mark.parametrize("term_id", [None, TERM_ID])
def test_course_cursor_round_trip(
    archived: bool,
    term_id: UUID | None,
) -> None:
    original = CourseCursor(
        created_at=CREATED_AT,
        id=COURSE_ID,
        archived=archived,
        term_id=term_id,
    )

    token = encode_course_cursor(original)

    decoded = decode_course_cursor(
        token,
        archived=archived,
        term_id=term_id,
    )

    assert decoded == original
    assert "=" not in token


def test_course_cursor_normalizes_timezone() -> None:
    original = CourseCursor(
        created_at=CREATED_AT.astimezone(timezone(timedelta(hours=-6))),
        id=COURSE_ID,
        archived=False,
        term_id=TERM_ID,
    )

    decoded = decode_course_cursor(
        encode_course_cursor(original),
        archived=False,
        term_id=TERM_ID,
    )

    assert decoded.created_at == CREATED_AT
    assert decoded.created_at.tzinfo is UTC


def test_course_cursor_rejects_naive_timestamp() -> None:
    cursor = CourseCursor(
        created_at=datetime(2027, 1, 11),
        id=COURSE_ID,
        archived=False,
    )

    with pytest.raises(ValueError):
        encode_course_cursor(cursor)


def test_course_cursor_rejects_archive_filter_mismatch() -> None:
    cursor = CourseCursor(
        created_at=CREATED_AT,
        id=COURSE_ID,
        archived=False,
        term_id=TERM_ID,
    )

    with pytest.raises(InvalidCourseCursor):
        decode_course_cursor(
            encode_course_cursor(cursor),
            archived=True,
            term_id=TERM_ID,
        )


@pytest.mark.parametrize(
    ("cursor_term_id", "requested_term_id"),
    [
        (TERM_ID, OTHER_TERM_ID),
        (TERM_ID, None),
        (None, TERM_ID),
    ],
)
def test_course_cursor_rejects_term_filter_mismatch(
    cursor_term_id: UUID | None,
    requested_term_id: UUID | None,
) -> None:
    cursor = CourseCursor(
        created_at=CREATED_AT,
        id=COURSE_ID,
        archived=False,
        term_id=cursor_term_id,
    )

    with pytest.raises(InvalidCourseCursor):
        decode_course_cursor(
            encode_course_cursor(cursor),
            archived=False,
            term_id=requested_term_id,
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
def test_course_cursor_rejects_invalid_token(
    token: str,
) -> None:
    with pytest.raises(InvalidCourseCursor):
        decode_course_cursor(
            token,
            archived=False,
        )


@pytest.mark.parametrize(
    "payload",
    [
        {},
        [],
        [1, CREATED_AT.isoformat()],
        [1, CREATED_AT.isoformat(), str(COURSE_ID), False],
        [2, CREATED_AT.isoformat(), str(COURSE_ID), False, None],
        [True, CREATED_AT.isoformat(), str(COURSE_ID), False, None],
        [1, "invalid-date", str(COURSE_ID), False, None],
        [1, "2027-01-11T12:00:00", str(COURSE_ID), False, None],
        [1, CREATED_AT.isoformat(), "invalid-uuid", False, None],
        [1, CREATED_AT.isoformat(), str(COURSE_ID), "false", None],
        [1, CREATED_AT.isoformat(), str(COURSE_ID), False, 123],
        [1, CREATED_AT.isoformat(), str(COURSE_ID), False, "invalid"],
    ],
)
def test_course_cursor_rejects_invalid_payload(
    payload: object,
) -> None:
    with pytest.raises(InvalidCourseCursor):
        decode_course_cursor(
            encode_payload(payload),
            archived=False,
        )


def test_course_cursor_rejects_noncanonical_timestamp() -> None:
    token = encode_payload(
        [
            1,
            "2027-01-11T12:30:45.123456Z",
            str(COURSE_ID),
            False,
            None,
        ]
    )

    with pytest.raises(InvalidCourseCursor):
        decode_course_cursor(
            token,
            archived=False,
        )


def test_course_cursor_rejects_noncanonical_uuid() -> None:
    token = encode_payload(
        [
            1,
            CREATED_AT.isoformat(),
            str(COURSE_ID).upper(),
            False,
            None,
        ]
    )

    with pytest.raises(InvalidCourseCursor):
        decode_course_cursor(
            token,
            archived=False,
        )
