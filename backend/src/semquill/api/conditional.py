import re
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request

IF_MATCH_PATTERN = re.compile(r'"([1-9][0-9]{0,9})"')

MAX_ENTITY_VERSION = 2_147_483_647

ENTITY_TAG = r'(?:W/)?"[\x21\x23-\x7e\x80-\xff]*"'

ENTITY_TAG_LIST = re.compile(rf"{ENTITY_TAG}(?:[ \t]*,[ \t]*{ENTITY_TAG})*")


def format_etag(version: int) -> str:
    """Format a strong ETag for a versioned entity."""
    return f'"{version}"'


def parse_if_match(value: str | None) -> int | None:
    """Parse a single strong version precondition."""
    if value is None:
        return None

    match = IF_MATCH_PATTERN.fullmatch(value.strip(" \t"))

    if match is None:
        raise HTTPException(status_code=400)

    version = int(match.group(1))

    if version > MAX_ENTITY_VERSION:
        raise HTTPException(status_code=400)

    return version


async def get_if_match_version(
    request: Request,
    if_match: Annotated[
        str | None,
        Header(
            alias="If-Match",
            description=('Optional strong version ETag, for example "1".'),
        ),
    ] = None,
) -> int | None:
    """Reject duplicate or malformed version preconditions."""
    if len(request.headers.getlist("If-Match")) > 1:
        raise HTTPException(status_code=400)

    return parse_if_match(if_match)


IfMatchVersion = Annotated[
    int | None,
    Depends(get_if_match_version),
]


def matches_if_none_match(
    value: str | None,
    version: int,
) -> bool:
    """Determine whether a conditional GET matches the ETag."""
    if value is None:
        return False

    value = value.strip(" \t")

    if value == "*":
        return True

    if ENTITY_TAG_LIST.fullmatch(value) is None:
        raise HTTPException(status_code=400)

    current_etag = format_etag(version)

    return any(
        match.group().removeprefix("W/") == current_etag
        for match in re.finditer(ENTITY_TAG, value)
    )
