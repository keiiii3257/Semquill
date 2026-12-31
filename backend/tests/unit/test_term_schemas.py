from datetime import date

import pytest
from pydantic import ValidationError

from semquill.api.schemas.term import (
    TermCreateRequest,
    TermPatch,
)
from semquill.application.term_types import TermCreate, TermUpdate

VALID_CREATE: dict[str, object] = {
    "name": "Spring 2027",
    "start_date": "2027-01-11",
    "end_date": "2027-05-07",
    "timezone": "America/Chicago",
}


def test_term_create_request() -> None:
    request = TermCreateRequest.model_validate(
        {
            **VALID_CREATE,
            "name": "  Spring 2027  ",
        }
    )

    assert request.to_create() == TermCreate(
        name="Spring 2027",
        start_date=date(2027, 1, 11),
        end_date=date(2027, 5, 7),
        timezone="America/Chicago",
    )


@pytest.mark.parametrize(
    "field",
    [
        "name",
        "start_date",
        "end_date",
        "timezone",
    ],
)
def test_term_create_requires_fields(field: str) -> None:
    payload = VALID_CREATE.copy()

    del payload[field]

    with pytest.raises(ValidationError):
        TermCreateRequest.model_validate(payload)


@pytest.mark.parametrize(
    "changes",
    [
        {"name": None},
        {"start_date": "2027-01-11T12:00:00Z"},
        {"timezone": "Invalid/Timezone"},
        {"archived": True},
    ],
)
def test_invalid_term_create(
    changes: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        TermCreateRequest.model_validate(
            {
                **VALID_CREATE,
                **changes,
            }
        )


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({}, {}),
        (
            {"name": "  Fall 2027  "},
            {"name": "Fall 2027"},
        ),
        (
            {"start_date": "2027-08-20"},
            {"start_date": date(2027, 8, 20)},
        ),
        (
            {"end_date": "2027-12-15"},
            {"end_date": date(2027, 12, 15)},
        ),
        (
            {"timezone": "Asia/Ho_Chi_Minh"},
            {"timezone": "Asia/Ho_Chi_Minh"},
        ),
        (
            {"archived": True},
            {"archived": True},
        ),
        (
            {"archived": False},
            {"archived": False},
        ),
    ],
)
def test_term_patch_to_update(
    payload: dict[str, object],
    expected: TermUpdate,
) -> None:
    patch = TermPatch.model_validate(payload)

    assert patch.to_update() == expected


@pytest.mark.parametrize(
    "payload",
    [
        {"name": None},
        {"name": "   "},
        {"name": 123},
        {"name": "Spring\n2027"},
        {"name": "x" * 101},
        {"start_date": None},
        {"start_date": 1800000000},
        {"start_date": "2027-1-11"},
        {"start_date": "2027-02-30"},
        {"start_date": "2027-01-11T00:00:00Z"},
        {"end_date": None},
        {"end_date": "invalid-date"},
        {"timezone": None},
        {"timezone": "Invalid/Timezone"},
        {"timezone": 123},
        {"archived": None},
        {"archived": "true"},
        {"id": "unauthorized"},
        {"user_id": "unauthorized"},
        {"version": 2},
        {"deleted_at": None},
    ],
)
def test_invalid_term_patch(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        TermPatch.model_validate(payload)
