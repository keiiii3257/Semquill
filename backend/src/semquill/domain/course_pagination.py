import base64
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

CURSOR_VERSION = 1
MAX_CURSOR_LENGTH = 512
CURSOR_PATTERN = re.compile(r"[A-Za-z0-9_-]+")


class InvalidCourseCursor(ValueError):
    """A course pagination cursor is invalid."""


@dataclass(frozen=True, slots=True)
class CourseCursor:
    created_at: datetime
    id: UUID
    archived: bool
    term_id: UUID | None = None


def encode_course_cursor(cursor: CourseCursor) -> str:
    """Encode a canonical, filter-aware course cursor."""
    if cursor.created_at.tzinfo is None or cursor.created_at.utcoffset() is None:
        raise ValueError("Cursor timestamp must be timezone-aware.")

    payload = [
        CURSOR_VERSION,
        cursor.created_at.astimezone(UTC).isoformat(),
        str(cursor.id),
        cursor.archived,
        str(cursor.term_id) if cursor.term_id is not None else None,
    ]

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


def decode_course_cursor(
    token: str,
    *,
    archived: bool,
    term_id: UUID | None = None,
) -> CourseCursor:
    """Decode and validate a cursor against the requested filters."""
    if (
        not 1 <= len(token) <= MAX_CURSOR_LENGTH
        or CURSOR_PATTERN.fullmatch(token) is None
    ):
        raise InvalidCourseCursor("Invalid course cursor.")

    try:
        padding = "=" * (-len(token) % 4)

        decoded = base64.b64decode(
            token + padding,
            altchars=b"-_",
            validate=True,
        )

        payload = json.loads(decoded.decode("utf-8"))

        if not isinstance(payload, list) or len(payload) != 5:
            raise ValueError("Invalid cursor payload.")

        version, timestamp, course_id, cursor_archived, cursor_term_id = payload

        if type(version) is not int or version != CURSOR_VERSION:
            raise ValueError("Unsupported cursor version.")

        if not isinstance(timestamp, str):
            raise ValueError("Invalid cursor timestamp.")

        if not isinstance(course_id, str):
            raise ValueError("Invalid cursor course ID.")

        if not isinstance(cursor_archived, bool):
            raise ValueError("Invalid cursor archive filter.")

        if cursor_term_id is not None and not isinstance(
            cursor_term_id,
            str,
        ):
            raise ValueError("Invalid cursor term ID.")

        created_at = datetime.fromisoformat(timestamp)

        if created_at.tzinfo is None or created_at.utcoffset() is None:
            raise ValueError("Cursor timestamp must be timezone-aware.")

        cursor = CourseCursor(
            created_at=created_at.astimezone(UTC),
            id=UUID(course_id),
            archived=cursor_archived,
            term_id=(UUID(cursor_term_id) if cursor_term_id is not None else None),
        )

    except (ValueError, OverflowError) as error:
        raise InvalidCourseCursor("Invalid course cursor.") from error

    if cursor.archived != archived or cursor.term_id != term_id:
        raise InvalidCourseCursor("Cursor filter mismatch.")

    if encode_course_cursor(cursor) != token:
        raise InvalidCourseCursor("Noncanonical course cursor.")

    return cursor
