from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import NonCallableMagicMock, create_autospec
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI

from semquill.api.deps import get_course_service
from semquill.application.course_service import CourseService
from semquill.application.course_types import (
    CourseCodeConflict,
    CourseCreate,
    CourseData,
    CourseNotFound,
    CoursePage,
    CourseTermArchived,
    CourseTermNotFound,
    CourseVersionConflict,
    InvalidCourseData,
    InvalidCourseQuery,
)

pytestmark = pytest.mark.anyio

COURSES_URL = "/api/v1/courses"

COURSE_ID = UUID("00000000-0000-4000-8000-000000000001")
TERM_ID = UUID("00000000-0000-4000-8000-000000000002")
DESTINATION_TERM_ID = UUID("00000000-0000-4000-8000-000000000003")

COURSE_URL = f"{COURSES_URL}/{COURSE_ID}"

VALID_CREATE = {
    "term_id": str(TERM_ID),
    "code": "CS 373",
    "title": "Software Engineering",
}


@pytest.fixture
def course_data() -> CourseData:
    timestamp = datetime(
        2027,
        1,
        1,
        18,
        0,
        tzinfo=UTC,
    )

    return CourseData(
        id=COURSE_ID,
        term_id=TERM_ID,
        code="CS 373",
        title="Software Engineering",
        instructor=None,
        color="#64748B",
        credit_hours=None,
        missing_policy="inherit",
        archived_at=None,
        version=1,
        created_at=timestamp,
        updated_at=timestamp,
    )


@pytest.fixture
def auth_headers(
    access_token: str,
) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
    }


@pytest.fixture
def mock_course_service(
    auth_app: FastAPI,
    course_data: CourseData,
) -> NonCallableMagicMock:
    service: NonCallableMagicMock = create_autospec(
        CourseService,
        instance=True,
        spec_set=True,
    )

    service.create_course.return_value = course_data
    service.get_course.return_value = course_data
    service.patch_course.return_value = course_data
    service.delete_course.return_value = None

    service.list_courses.return_value = CoursePage(
        data=(course_data,),
        next_cursor=None,
    )

    def override_course_service() -> NonCallableMagicMock:
        return service

    auth_app.dependency_overrides[get_course_service] = override_course_service

    return service


def assert_problem(
    response: httpx.Response,
    status: int,
    code: str,
) -> None:
    assert response.status_code == status

    assert response.headers["content-type"].startswith("application/problem+json")

    body = response.json()

    assert body["status"] == status
    assert body["code"] == code
    assert body["type"] == f"/problems/{code}"
    assert body["request_id"] == response.headers["X-Request-ID"]


def assert_service_not_called(
    service: NonCallableMagicMock,
) -> None:
    service.create_course.assert_not_awaited()
    service.get_course.assert_not_awaited()
    service.list_courses.assert_not_awaited()
    service.patch_course.assert_not_awaited()
    service.delete_course.assert_not_awaited()


@pytest.mark.parametrize(
    ("method", "url", "payload"),
    [
        ("GET", COURSES_URL, None),
        ("POST", COURSES_URL, VALID_CREATE),
        ("GET", COURSE_URL, None),
        ("PATCH", COURSE_URL, {}),
        ("DELETE", COURSE_URL, None),
    ],
)
async def test_courses_require_authentication(
    client: httpx.AsyncClient,
    mock_course_service: NonCallableMagicMock,
    method: str,
    url: str,
    payload: dict[str, object] | None,
) -> None:
    response = await client.request(
        method,
        url,
        json=payload,
    )

    assert_problem(response, 401, "unauthorized")

    assert response.headers["WWW-Authenticate"] == "Bearer"

    assert_service_not_called(mock_course_service)


@pytest.mark.parametrize(
    ("method", "url", "payload"),
    [
        ("GET", COURSES_URL, None),
        ("POST", COURSES_URL, VALID_CREATE),
        ("GET", COURSE_URL, None),
        ("PATCH", COURSE_URL, {}),
        ("DELETE", COURSE_URL, None),
    ],
)
async def test_courses_reject_invalid_token(
    client: httpx.AsyncClient,
    mock_course_service: NonCallableMagicMock,
    method: str,
    url: str,
    payload: dict[str, object] | None,
) -> None:
    response = await client.request(
        method,
        url,
        headers={
            "Authorization": "Bearer invalid-token",
        },
        json=payload,
    )

    assert_problem(response, 401, "unauthorized")

    assert_service_not_called(mock_course_service)


@pytest.mark.parametrize(
    ("method", "url", "payload"),
    [
        ("GET", COURSES_URL, None),
        ("POST", COURSES_URL, VALID_CREATE),
        ("GET", COURSE_URL, None),
        ("PATCH", COURSE_URL, {}),
        ("DELETE", COURSE_URL, None),
    ],
)
async def test_courses_authentication_unavailable(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
    jwks_status: list[int],
    method: str,
    url: str,
    payload: dict[str, object] | None,
) -> None:
    jwks_status[0] = 503

    response = await client.request(
        method,
        url,
        headers=auth_headers,
        json=payload,
    )

    assert_problem(response, 503, "service_unavailable")

    assert "Retry-After" in response.headers

    assert_service_not_called(mock_course_service)


async def test_create_course(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    mock_course_service: NonCallableMagicMock,
) -> None:
    response = await client.post(
        COURSES_URL,
        headers=auth_headers,
        json=VALID_CREATE,
    )

    assert response.status_code == 201

    assert response.headers["Location"] == COURSE_URL
    assert response.headers["ETag"] == '"1"'
    assert response.headers["Cache-Control"] == "no-store"

    assert response.json() == {
        "id": str(COURSE_ID),
        "term_id": str(TERM_ID),
        "code": "CS 373",
        "title": "Software Engineering",
        "instructor": None,
        "color": "#64748B",
        "credit_hours": None,
        "missing_policy": "inherit",
        "archived_at": None,
        "version": 1,
        "created_at": "2027-01-01T18:00:00Z",
        "updated_at": "2027-01-01T18:00:00Z",
    }

    mock_course_service.create_course.assert_awaited_once_with(
        user_id,
        CourseCreate(
            term_id=TERM_ID,
            code="CS 373",
            title="Software Engineering",
        ),
    )


async def test_create_course_normalizes_fields(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    course_data: CourseData,
    mock_course_service: NonCallableMagicMock,
) -> None:
    mock_course_service.create_course.return_value = replace(
        course_data,
        instructor="Professor Smith",
        color="#BF5700",
        credit_hours=Decimal("3.0"),
        missing_policy="exclude",
    )

    response = await client.post(
        COURSES_URL,
        headers=auth_headers,
        json={
            "term_id": str(TERM_ID),
            "code": "  CS 373  ",
            "title": "  Software Engineering  ",
            "instructor": "  Professor Smith  ",
            "color": "#bf5700",
            "credit_hours": 3.0,
            "missing_policy": "exclude",
        },
    )

    assert response.status_code == 201

    mock_course_service.create_course.assert_awaited_once_with(
        user_id,
        CourseCreate(
            term_id=TERM_ID,
            code="CS 373",
            title="Software Engineering",
            instructor="Professor Smith",
            color="#BF5700",
            credit_hours=Decimal("3.0"),
            missing_policy="exclude",
        ),
    )

    body = response.json()

    assert body["code"] == "CS 373"
    assert body["color"] == "#BF5700"
    assert body["credit_hours"] == "3.0"
    assert body["missing_policy"] == "exclude"


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (
            CourseCodeConflict(),
            409,
            "course_code_conflict",
        ),
        (
            CourseTermArchived(),
            409,
            "course_term_archived",
        ),
        (
            CourseTermNotFound(),
            404,
            "not_found",
        ),
    ],
)
async def test_create_course_conflicts(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
    error: Exception,
    status: int,
    code: str,
) -> None:
    mock_course_service.create_course.side_effect = error

    response = await client.post(
        COURSES_URL,
        headers=auth_headers,
        json=VALID_CREATE,
    )

    assert_problem(response, status, code)

    mock_course_service.create_course.assert_awaited_once()


async def test_list_courses_default(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    mock_course_service: NonCallableMagicMock,
) -> None:
    response = await client.get(
        COURSES_URL,
        headers=auth_headers,
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"

    body = response.json()

    assert len(body["data"]) == 1
    assert body["data"][0]["id"] == str(COURSE_ID)
    assert body["next_cursor"] is None

    mock_course_service.list_courses.assert_awaited_once_with(
        user_id,
        term_id=None,
        archived=False,
        limit=50,
        cursor=None,
    )


@pytest.mark.parametrize("archived", [False, True])
async def test_list_courses_filters(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    course_data: CourseData,
    mock_course_service: NonCallableMagicMock,
    archived: bool,
) -> None:
    result = replace(
        course_data,
        archived_at=course_data.created_at if archived else None,
    )

    mock_course_service.list_courses.return_value = CoursePage(
        data=(result,),
        next_cursor="next-page",
    )

    response = await client.get(
        COURSES_URL,
        headers=auth_headers,
        params={
            "term_id": str(TERM_ID),
            "archived": str(archived).lower(),
            "limit": 10,
            "cursor": "current-page",
        },
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"

    body = response.json()

    assert len(body["data"]) == 1
    assert body["next_cursor"] == "next-page"

    assert (body["data"][0]["archived_at"] is not None) == archived

    mock_course_service.list_courses.assert_awaited_once_with(
        user_id,
        term_id=TERM_ID,
        archived=archived,
        limit=10,
        cursor="current-page",
    )


async def test_list_courses_empty(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
) -> None:
    mock_course_service.list_courses.return_value = CoursePage(
        data=(),
        next_cursor=None,
    )

    response = await client.get(
        COURSES_URL,
        headers=auth_headers,
        params={"term_id": str(TERM_ID)},
    )

    assert response.status_code == 200

    assert response.json() == {
        "data": [],
        "next_cursor": None,
    }


async def test_list_courses_invalid_cursor(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
) -> None:
    mock_course_service.list_courses.side_effect = InvalidCourseQuery(
        "Invalid pagination cursor"
    )

    response = await client.get(
        COURSES_URL,
        headers=auth_headers,
        params={"cursor": "invalid-cursor"},
    )

    assert_problem(response, 400, "bad_request")


async def test_list_courses_term_not_found(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
) -> None:
    mock_course_service.list_courses.side_effect = CourseTermNotFound()

    response = await client.get(
        COURSES_URL,
        headers=auth_headers,
        params={"term_id": str(TERM_ID)},
    )

    assert_problem(response, 404, "not_found")


@pytest.mark.parametrize(
    ("etag", "expected_status"),
    [
        (None, 200),
        ('"2"', 200),
        ('"1"', 304),
        ('W/"1"', 304),
        ("*", 304),
        ('"2", "1"', 304),
    ],
)
async def test_get_course_conditional(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    mock_course_service: NonCallableMagicMock,
    etag: str | None,
    expected_status: int,
) -> None:
    headers = auth_headers.copy()

    headers["Origin"] = "http://localhost:5173"

    if etag is not None:
        headers["If-None-Match"] = etag

    response = await client.get(
        COURSE_URL,
        headers=headers,
    )

    assert response.status_code == expected_status
    assert response.headers["ETag"] == '"1"'

    assert response.headers["Cache-Control"] == ("private, max-age=0, must-revalidate")

    vary = {value.strip().lower() for value in response.headers["Vary"].split(",")}

    assert "authorization" in vary
    assert "origin" in vary

    if expected_status == 304:
        assert response.content == b""

    else:
        assert response.json()["id"] == str(COURSE_ID)

    mock_course_service.get_course.assert_awaited_once_with(
        user_id,
        COURSE_ID,
    )


async def test_get_course_multiple_if_none_match_headers(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
) -> None:
    headers = [
        *auth_headers.items(),
        ("If-None-Match", '"2"'),
        ("If-None-Match", '"1"'),
    ]

    response = await client.get(
        COURSE_URL,
        headers=headers,
    )

    assert response.status_code == 304
    assert response.content == b""
    assert response.headers["ETag"] == '"1"'

    mock_course_service.get_course.assert_awaited_once()


async def test_get_course_invalid_if_none_match(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
) -> None:
    response = await client.get(
        COURSE_URL,
        headers={
            **auth_headers,
            "If-None-Match": "1",
        },
    )

    assert_problem(response, 400, "bad_request")

    mock_course_service.get_course.assert_awaited_once()


@pytest.mark.parametrize(
    "etag",
    [None, "*", '"1"'],
)
async def test_get_course_not_found(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    mock_course_service: NonCallableMagicMock,
    etag: str | None,
) -> None:
    mock_course_service.get_course.side_effect = CourseNotFound()

    headers = auth_headers.copy()

    if etag is not None:
        headers["If-None-Match"] = etag

    response = await client.get(
        COURSE_URL,
        headers=headers,
    )

    assert_problem(response, 404, "not_found")

    mock_course_service.get_course.assert_awaited_once_with(
        user_id,
        COURSE_ID,
    )


@pytest.mark.parametrize(
    ("etag", "expected_version"),
    [
        (None, None),
        ('"1"', 1),
    ],
)
async def test_patch_course(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    course_data: CourseData,
    mock_course_service: NonCallableMagicMock,
    etag: str | None,
    expected_version: int | None,
) -> None:
    mock_course_service.patch_course.return_value = replace(
        course_data,
        title="Advanced Software Engineering",
        version=2,
    )

    headers = auth_headers.copy()

    if etag is not None:
        headers["If-Match"] = etag

    response = await client.patch(
        COURSE_URL,
        headers=headers,
        json={
            "title": " Advanced Software Engineering ",
        },
    )

    assert response.status_code == 200
    assert response.headers["ETag"] == '"2"'
    assert response.headers["Cache-Control"] == "no-store"

    assert response.json()["title"] == "Advanced Software Engineering"
    assert response.json()["version"] == 2

    mock_course_service.patch_course.assert_awaited_once_with(
        user_id,
        COURSE_ID,
        {"title": "Advanced Software Engineering"},
        expected_version=expected_version,
    )


async def test_patch_course_empty(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    mock_course_service: NonCallableMagicMock,
) -> None:
    response = await client.patch(
        COURSE_URL,
        headers=auth_headers,
        json={},
    )

    assert response.status_code == 200
    assert response.headers["ETag"] == '"1"'

    mock_course_service.patch_course.assert_awaited_once_with(
        user_id,
        COURSE_ID,
        {},
        expected_version=None,
    )


async def test_patch_course_clear_nullable_fields(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    course_data: CourseData,
    mock_course_service: NonCallableMagicMock,
) -> None:
    mock_course_service.patch_course.return_value = replace(
        course_data,
        instructor=None,
        credit_hours=None,
        version=2,
    )

    response = await client.patch(
        COURSE_URL,
        headers={
            **auth_headers,
            "If-Match": '"1"',
        },
        json={
            "instructor": None,
            "credit_hours": None,
        },
    )

    assert response.status_code == 200

    assert response.json()["instructor"] is None
    assert response.json()["credit_hours"] is None

    mock_course_service.patch_course.assert_awaited_once_with(
        user_id,
        COURSE_ID,
        {
            "instructor": None,
            "credit_hours": None,
        },
        expected_version=1,
    )


async def test_patch_course_move_to_another_term(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    course_data: CourseData,
    mock_course_service: NonCallableMagicMock,
) -> None:
    mock_course_service.patch_course.return_value = replace(
        course_data,
        term_id=DESTINATION_TERM_ID,
        version=2,
    )

    response = await client.patch(
        COURSE_URL,
        headers={
            **auth_headers,
            "If-Match": '"1"',
        },
        json={
            "term_id": str(DESTINATION_TERM_ID),
        },
    )

    assert response.status_code == 200
    assert response.headers["ETag"] == '"2"'

    assert response.json()["term_id"] == str(DESTINATION_TERM_ID)

    mock_course_service.patch_course.assert_awaited_once_with(
        user_id,
        COURSE_ID,
        {"term_id": DESTINATION_TERM_ID},
        expected_version=1,
    )


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (
            CourseNotFound(),
            404,
            "not_found",
        ),
        (
            CourseTermNotFound(),
            404,
            "not_found",
        ),
        (
            CourseCodeConflict(),
            409,
            "course_code_conflict",
        ),
        (
            CourseTermArchived(),
            409,
            "course_term_archived",
        ),
        (
            CourseVersionConflict(),
            412,
            "precondition_failed",
        ),
    ],
)
async def test_patch_course_conflicts(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
    error: Exception,
    status: int,
    code: str,
) -> None:
    mock_course_service.patch_course.side_effect = error

    response = await client.patch(
        COURSE_URL,
        headers={
            **auth_headers,
            "If-Match": '"1"',
        },
        json={
            "term_id": str(DESTINATION_TERM_ID),
        },
    )

    assert_problem(response, status, code)


@pytest.mark.parametrize("archived", [False, True])
async def test_patch_course_archive_state(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    course_data: CourseData,
    mock_course_service: NonCallableMagicMock,
    archived: bool,
) -> None:
    mock_course_service.patch_course.return_value = replace(
        course_data,
        archived_at=course_data.created_at if archived else None,
        version=2,
    )

    response = await client.patch(
        COURSE_URL,
        headers={
            **auth_headers,
            "If-Match": '"1"',
        },
        json={"archived": archived},
    )

    assert response.status_code == 200
    assert response.headers["ETag"] == '"2"'

    assert (response.json()["archived_at"] is not None) == archived

    mock_course_service.patch_course.assert_awaited_once_with(
        user_id,
        COURSE_ID,
        {"archived": archived},
        expected_version=1,
    )


async def test_delete_course_defaults_to_archive(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    mock_course_service: NonCallableMagicMock,
) -> None:
    response = await client.delete(
        COURSE_URL,
        headers=auth_headers,
    )

    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["Cache-Control"] == "no-store"

    mock_course_service.delete_course.assert_awaited_once_with(
        user_id,
        COURSE_ID,
        hard=False,
        expected_version=None,
    )


@pytest.mark.parametrize("hard", [False, True])
async def test_delete_course(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    mock_course_service: NonCallableMagicMock,
    hard: bool,
) -> None:
    response = await client.delete(
        COURSE_URL,
        headers={
            **auth_headers,
            "If-Match": '"1"',
        },
        params={
            "hard": str(hard).lower(),
        },
    )

    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["Cache-Control"] == "no-store"

    mock_course_service.delete_course.assert_awaited_once_with(
        user_id,
        COURSE_ID,
        hard=hard,
        expected_version=1,
    )


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (
            CourseNotFound(),
            404,
            "not_found",
        ),
        (
            CourseVersionConflict(),
            412,
            "precondition_failed",
        ),
    ],
)
async def test_delete_course_conflicts(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
    error: Exception,
    status: int,
    code: str,
) -> None:
    mock_course_service.delete_course.side_effect = error

    response = await client.delete(
        COURSE_URL,
        headers={
            **auth_headers,
            "If-Match": '"1"',
        },
        params={"hard": "true"},
    )

    assert_problem(response, status, code)


@pytest.mark.parametrize(
    ("fields", "pointer"),
    [
        ({"term_id": "invalid-uuid"}, "/term_id"),
        ({"term_id": None}, "/term_id"),
        ({"code": ""}, "/code"),
        ({"code": " "}, "/code"),
        ({"code": "A" * 31}, "/code"),
        ({"title": None}, "/title"),
        ({"title": "A" * 201}, "/title"),
        ({"instructor": ""}, "/instructor"),
        ({"color": "#XYZXYZ"}, "/color"),
        ({"credit_hours": -1}, "/credit_hours"),
        ({"credit_hours": 100}, "/credit_hours"),
        ({"credit_hours": 3.14}, "/credit_hours"),
        ({"credit_hours": True}, "/credit_hours"),
        ({"missing_policy": "invalid"}, "/missing_policy"),
        ({"user_id": str(COURSE_ID)}, "/user_id"),
        ({"id": str(COURSE_ID)}, "/id"),
        ({"version": 1}, "/version"),
        ({"archived": True}, "/archived"),
        ({"deleted_at": None}, "/deleted_at"),
    ],
)
async def test_create_course_validation(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
    fields: dict[str, object],
    pointer: str,
) -> None:
    response = await client.post(
        COURSES_URL,
        headers=auth_headers,
        json={
            **VALID_CREATE,
            **fields,
        },
    )

    assert_problem(response, 422, "validation_error")

    assert pointer in {issue["pointer"] for issue in response.json()["errors"]}

    mock_course_service.create_course.assert_not_awaited()


@pytest.mark.parametrize(
    "field_name",
    ["term_id", "code", "title"],
)
async def test_create_course_requires_fields(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
    field_name: str,
) -> None:
    payload = {key: value for key, value in VALID_CREATE.items() if key != field_name}

    response = await client.post(
        COURSES_URL,
        headers=auth_headers,
        json=payload,
    )

    assert_problem(response, 422, "validation_error")

    assert f"/{field_name}" in {issue["pointer"] for issue in response.json()["errors"]}

    mock_course_service.create_course.assert_not_awaited()


@pytest.mark.parametrize(
    ("payload", "pointer"),
    [
        ({"term_id": None}, "/term_id"),
        ({"term_id": "invalid"}, "/term_id"),
        ({"code": None}, "/code"),
        ({"title": None}, "/title"),
        ({"color": None}, "/color"),
        ({"color": "#123"}, "/color"),
        ({"missing_policy": None}, "/missing_policy"),
        ({"credit_hours": 3.15}, "/credit_hours"),
        ({"archived": "true"}, "/archived"),
        ({"archived": None}, "/archived"),
        ({"user_id": str(COURSE_ID)}, "/user_id"),
        ({"id": str(COURSE_ID)}, "/id"),
        ({"version": 2}, "/version"),
        ({"archived_at": None}, "/archived_at"),
        ({"deleted_at": None}, "/deleted_at"),
        ({"created_at": None}, "/created_at"),
        ({"updated_at": None}, "/updated_at"),
    ],
)
async def test_patch_course_validation(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
    payload: dict[str, object],
    pointer: str,
) -> None:
    response = await client.patch(
        COURSE_URL,
        headers=auth_headers,
        json=payload,
    )

    assert_problem(response, 422, "validation_error")

    assert pointer in {issue["pointer"] for issue in response.json()["errors"]}

    mock_course_service.patch_course.assert_not_awaited()


@pytest.mark.parametrize(
    "params",
    [
        {"limit": "0"},
        {"limit": "201"},
        {"limit": "invalid"},
        {"term_id": "invalid-uuid"},
        {"archived": "invalid"},
    ],
)
async def test_list_courses_query_validation(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
    params: dict[str, str],
) -> None:
    response = await client.get(
        COURSES_URL,
        headers=auth_headers,
        params=params,
    )

    assert_problem(response, 422, "validation_error")

    mock_course_service.list_courses.assert_not_awaited()


@pytest.mark.parametrize(
    "method",
    ["GET", "PATCH", "DELETE"],
)
async def test_course_invalid_path_identifier(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
    method: str,
) -> None:
    response = await client.request(
        method,
        f"{COURSES_URL}/invalid-uuid",
        headers=auth_headers,
        json={} if method == "PATCH" else None,
    )

    assert_problem(response, 422, "validation_error")

    assert_service_not_called(mock_course_service)


@pytest.mark.parametrize(
    "method",
    ["PATCH", "DELETE"],
)
@pytest.mark.parametrize(
    "etag",
    [
        "1",
        'W/"1"',
        "*",
        '"0"',
        '"-1"',
        '"2147483648"',
        '"1", "2"',
    ],
)
async def test_course_invalid_if_match_header(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
    method: str,
    etag: str,
) -> None:
    response = await client.request(
        method,
        COURSE_URL,
        headers={
            **auth_headers,
            "If-Match": etag,
        },
        json={} if method == "PATCH" else None,
    )

    assert_problem(response, 400, "bad_request")

    assert_service_not_called(mock_course_service)


@pytest.mark.parametrize(
    "method",
    ["PATCH", "DELETE"],
)
async def test_course_duplicate_if_match_headers(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
    method: str,
) -> None:
    headers = [
        *auth_headers.items(),
        ("If-Match", '"1"'),
        ("If-Match", '"2"'),
    ]

    response = await client.request(
        method,
        COURSE_URL,
        headers=headers,
        json={} if method == "PATCH" else None,
    )

    assert_problem(response, 400, "bad_request")

    assert_service_not_called(mock_course_service)


@pytest.mark.parametrize(
    ("method", "url", "service_method"),
    [
        ("POST", COURSES_URL, "create_course"),
        ("PATCH", COURSE_URL, "patch_course"),
    ],
)
async def test_course_business_validation(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
    method: str,
    url: str,
    service_method: str,
) -> None:
    getattr(
        mock_course_service,
        service_method,
    ).side_effect = InvalidCourseData(
        "credit_hours",
        "Invalid credit hours.",
    )

    response = await client.request(
        method,
        url,
        headers=auth_headers,
        json=VALID_CREATE if method == "POST" else {},
    )

    assert_problem(response, 422, "validation_error")

    assert response.json()["errors"] == [
        {
            "pointer": "/credit_hours",
            "detail": "Invalid credit hours.",
        }
    ]


async def test_create_course_malformed_json(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
) -> None:
    response = await client.post(
        COURSES_URL,
        headers={
            **auth_headers,
            "Content-Type": "application/json",
        },
        content='{"code":',
    )

    assert_problem(response, 400, "malformed_request")

    mock_course_service.create_course.assert_not_awaited()


async def test_delete_course_invalid_hard_parameter(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_course_service: NonCallableMagicMock,
) -> None:
    response = await client.delete(
        COURSE_URL,
        headers=auth_headers,
        params={"hard": "invalid"},
    )

    assert_problem(response, 422, "validation_error")

    mock_course_service.delete_course.assert_not_awaited()


def test_openapi_documents_courses(
    app: FastAPI,
) -> None:
    document = app.openapi()

    collection = document["paths"]["/api/v1/courses"]

    resource = document["paths"]["/api/v1/courses/{course_id}"]

    operations = [
        (collection["get"], "listCourses", "200"),
        (collection["post"], "createCourse", "201"),
        (resource["get"], "getCourse", "200"),
        (resource["patch"], "patchCourse", "200"),
        (resource["delete"], "deleteCourse", "204"),
    ]

    for operation, operation_id, success_status in operations:
        assert operation["operationId"] == operation_id

        assert {
            "SupabaseBearer": [],
        } in operation["security"]

        responses = operation["responses"]

        assert success_status in responses

        for status in ("401", "500", "503"):
            assert "application/problem+json" in (responses[status]["content"])

        assert "X-Request-ID" in (responses[success_status]["headers"])

    created = collection["post"]["responses"]["201"]

    assert "Location" in created["headers"]
    assert "ETag" in created["headers"]
    assert "Cache-Control" in created["headers"]

    retrieved = resource["get"]["responses"]["200"]

    assert "ETag" in retrieved["headers"]
    assert "Vary" in retrieved["headers"]
    assert "Cache-Control" in retrieved["headers"]

    not_modified = resource["get"]["responses"]["304"]

    assert "ETag" in not_modified["headers"]
    assert "Vary" in not_modified["headers"]
    assert "Cache-Control" in not_modified["headers"]
    assert "content" not in not_modified

    assert "content" not in (resource["delete"]["responses"]["204"])

    for operation in (
        collection["post"],
        resource["patch"],
    ):
        assert "application/problem+json" in (operation["responses"]["409"]["content"])

    for method in ("patch", "delete"):
        assert "412" in resource[method]["responses"]

        assert any(
            parameter["name"] == "If-Match" and parameter["in"] == "header"
            for parameter in resource[method]["parameters"]
        )

    assert any(
        parameter["name"] == "If-None-Match" and parameter["in"] == "header"
        for parameter in resource["get"]["parameters"]
    )

    query_parameters = {
        parameter["name"]
        for parameter in collection["get"]["parameters"]
        if parameter["in"] == "query"
    }

    assert {
        "term_id",
        "archived",
        "limit",
        "cursor",
    }.issubset(query_parameters)

    assert any(
        parameter["name"] == "hard" and parameter["in"] == "query"
        for parameter in resource["delete"]["parameters"]
    )


def test_openapi_course_schemas(
    app: FastAPI,
) -> None:
    document = app.openapi()
    schemas = document["components"]["schemas"]

    create_schema = schemas["CourseCreateRequest"]
    patch_schema = schemas["CoursePatch"]
    response_schema = schemas["CourseResponse"]

    assert set(create_schema["required"]) == {
        "term_id",
        "code",
        "title",
    }

    assert create_schema["additionalProperties"] is False
    assert patch_schema["additionalProperties"] is False

    assert not patch_schema.get("required")

    assert "archived" in patch_schema["properties"]

    read_only_fields = {
        "id",
        "user_id",
        "version",
        "created_at",
        "updated_at",
        "archived_at",
        "deleted_at",
    }

    for schema in (create_schema, patch_schema):
        assert read_only_fields.isdisjoint(schema["properties"])

    assert {
        "id",
        "term_id",
        "code",
        "title",
        "instructor",
        "color",
        "credit_hours",
        "missing_policy",
        "archived_at",
        "version",
        "created_at",
        "updated_at",
    } == set(response_schema["properties"])
