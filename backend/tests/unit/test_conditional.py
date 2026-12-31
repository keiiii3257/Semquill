import pytest
from fastapi import HTTPException

from semquill.api.conditional import (
    format_etag,
    matches_if_none_match,
    parse_if_match,
)


def test_format_etag() -> None:
    assert format_etag(1) == '"1"'
    assert format_etag(42) == '"42"'


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ('"1"', 1),
        ('"42"', 42),
        ('  "2"  ', 2),
        ('"2147483647"', 2147483647),
    ],
)
def test_valid_if_match(
    value: str | None,
    expected: int | None,
) -> None:
    assert parse_if_match(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "1",
        '"0"',
        '"-1"',
        '"01"',
        '"1.5"',
        'W/"1"',
        '"1", "2"',
        "*",
        '"2147483648"',
        '"99999999999999999999"',
    ],
)
def test_invalid_if_match(value: str) -> None:
    with pytest.raises(HTTPException) as error:
        parse_if_match(value)

    assert error.value.status_code == 400


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, False),
        ('"2"', True),
        ('"1"', False),
        ('W/"2"', True),
        ("*", True),
        ('"1", "2"', True),
        ('"1", W/"2"', True),
        ('"opaque,tag", "2"', True),
        ('"opaque,tag"', False),
        ('  "2"  ', True),
    ],
)
def test_if_none_match(
    value: str | None,
    expected: bool,
) -> None:
    assert (
        matches_if_none_match(
            value,
            version=2,
        )
        is expected
    )


@pytest.mark.parametrize(
    "value",
    [
        "",
        "2",
        "W/2",
        '"2",',
        '*, "2"',
    ],
)
def test_malformed_if_none_match(value: str) -> None:
    with pytest.raises(HTTPException) as error:
        matches_if_none_match(
            value,
            version=2,
        )

    assert error.value.status_code == 400
