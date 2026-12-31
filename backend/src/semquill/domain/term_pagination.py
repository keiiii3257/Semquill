import base64
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

MAX_CURSOR_LENGTH = 512
CURSOR_VERSION = 1

CURSOR_PATTERN = re.compile(r"[A-Za-z0-9_-]+")


class InvalidTermCursor(ValueError):
    """A term pagination cursor is invalid."""


@dataclass(frozen=True, slots=True)
class TermCursor:
    created_at: datetime
    id: UUID
    archived: bool


def encode_term_cursor(cursor: TermCursor) -> str:
    """Encode a stable term pagination boundary."""
    if cursor.created_at.utcoffset() is None:
        raise ValueError("Cursor timestamp must be timezone-aware")

    payload = [
        CURSOR_VERSION,
        cursor.created_at.astimezone(UTC).isoformat(
            timespec="microseconds",
        ),
        str(cursor.id),
        cursor.archived,
    ]

    raw = json.dumps(
        payload,
        separators=(",", ":"),
    ).encode("utf-8")

    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_term_cursor(
    token: str,
    *,
    archived: bool,
) -> TermCursor:
    """Decode and validate a cursor for the requested filter."""
    if (
        not token
        or len(token) > MAX_CURSOR_LENGTH
        or CURSOR_PATTERN.fullmatch(token) is None
    ):
        raise InvalidTermCursor("Invalid term cursor")

    try:
        padding = "=" * (-len(token) % 4)

        raw = base64.b64decode(
            token + padding,
            altchars=b"-_",
            validate=True,
        )

        payload = json.loads(raw)

        if not isinstance(payload, list) or len(payload) != 4:
            raise ValueError("Unexpected cursor structure")

        version, timestamp, term_id, cursor_archived = payload

        if (
            type(version) is not int
            or version != CURSOR_VERSION
            or not isinstance(timestamp, str)
            or not isinstance(term_id, str)
            or not isinstance(cursor_archived, bool)
        ):
            raise ValueError("Unexpected cursor values")

        created_at = datetime.fromisoformat(timestamp)

        if created_at.utcoffset() is None:
            raise ValueError("Cursor timestamp lacks timezone")

        cursor = TermCursor(
            created_at=created_at.astimezone(UTC),
            id=UUID(term_id),
            archived=cursor_archived,
        )

        if cursor.archived != archived:
            raise ValueError("Cursor filter mismatch")

        if encode_term_cursor(cursor) != token:
            raise ValueError("Noncanonical cursor")

        return cursor

    except (ValueError, OverflowError) as error:
        raise InvalidTermCursor("Invalid term cursor") from error
