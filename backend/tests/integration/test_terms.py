from dataclasses import replace
from datetime import UTC, date, datetime
from unittest.mock import NonCallableMagicMock, create_autospec
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI

from semquill.api.deps import get_term_service
from semquill.application.term_service import TermService
from semquill.application.term_types import (
    InvalidTermData,
    InvalidTermQuery,
    TermCreate,
    TermData,
    TermHasCourses,
    TermNotFound,
    TermPage,
    TermVersionConflict,
)

pytestmark = pytest.mark.anyio

TERMS_URL = "/api/v1/terms"

TERM_ID = UUID("00000000-0000-4000-8000-000000000001")

TERM_URL = f"{TERMS_URL}/{TERM_ID}"

VALID_CREATE = {
    "name": "Spring 2027",
    "start_date": "2027-01-11",
    "end_date": "2027-05-07",
    "timezone": "America/Chicago",
}


@pytest.fixture
def term_data() -> TermData:
    timestamp = datetime(
        2026,
        12,
        30,
        18,
        0,
        tzinfo=UTC,
    )

    return TermData(
        id=TERM_ID,
        name="Spring 2027",
        start_date=date(2027, 1, 11),
        end_date=date(2027, 5, 7),
        timezone="America/Chicago",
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
def mock_term_service(
    auth_app: FastAPI,
    term_data: TermData,
) -> NonCallableMagicMock:
    service: NonCallableMagicMock = create_autospec(
        TermService,
        instance=True,
        spec_set=True,
    )

    service.create_term.return_value = term_data
    service.get_term.return_value = term_data
    service.patch_term.return_value = term_data
    service.delete_term.return_value = None

    service.list_terms.return_value = TermPage(
        data=(term_data,),
        next_cursor=None,
    )

    def override_term_service() -> NonCallableMagicMock:
        return service

    auth_app.dependency_overrides[get_term_service] = override_term_service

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


@pytest.mark.parametrize(
    ("method", "url", "payload"),
    [
        ("GET", TERMS_URL, None),
        ("POST", TERMS_URL, VALID_CREATE),
        ("GET", TERM_URL, None),
        ("PATCH", TERM_URL, {}),
        ("DELETE", TERM_URL, None),
    ],
)
async def test_terms_require_authentication(
    client: httpx.AsyncClient,
    mock_term_service: NonCallableMagicMock,
    method: str,
    url: str,
    payload: dict[str, object] | None,
) -> None:
    response = await client.request(
        method,
        url,
        json=payload,
    )

    assert_problem(
        response,
        401,
        "unauthorized",
    )

    assert response.headers["WWW-Authenticate"] == "Bearer"

    mock_term_service.list_terms.assert_not_awaited()
    mock_term_service.create_term.assert_not_awaited()
    mock_term_service.get_term.assert_not_awaited()
    mock_term_service.patch_term.assert_not_awaited()
    mock_term_service.delete_term.assert_not_awaited()


def test_openapi_documents_terms(
    app: FastAPI,
) -> None:
    document = app.openapi()

    collection = document["paths"]["/api/v1/terms"]
    resource = document["paths"]["/api/v1/terms/{term_id}"]

    operations = [
        (collection["get"], "listTerms", "200"),
        (collection["post"], "createTerm", "201"),
        (resource["get"], "getTerm", "200"),
        (resource["patch"], "patchTerm", "200"),
        (resource["delete"], "deleteTerm", "204"),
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

    not_modified = resource["get"]["responses"]["304"]

    assert "ETag" in not_modified["headers"]
    assert "Vary" in not_modified["headers"]
    assert "content" not in not_modified

    assert "content" not in (resource["delete"]["responses"]["204"])

    for method in ("patch", "delete"):
        assert "412" in resource[method]["responses"]

        assert any(
            parameter["name"] == "If-Match" and parameter["in"] == "header"
            for parameter in resource[method]["parameters"]
        )

    schemas = document["components"]["schemas"]

    patch_schema = schemas["TermPatch"]

    assert not patch_schema.get("required")

    assert patch_schema["properties"]["archived"]["type"] == "boolean"
    assert patch_schema["properties"]["start_date"]["format"] == "date"
    assert patch_schema["properties"]["name"]["type"] == "string"


@pytest.mark.parametrize("archived", [False, True])
async def test_list_terms(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    term_data: TermData,
    mock_term_service: NonCallableMagicMock,
    archived: bool,
) -> None:
    mock_term_service.list_terms.return_value = TermPage(
        data=(term_data,),
        next_cursor="next-page",
    )

    response = await client.get(
        TERMS_URL,
        headers=auth_headers,
        params={
            "archived": str(archived).lower(),
            "limit": 10,
            "cursor": "current-page",
        },
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"

    body = response.json()

    assert len(body["data"]) == 1
    assert body["data"][0]["id"] == str(TERM_ID)
    assert body["next_cursor"] == "next-page"

    mock_term_service.list_terms.assert_awaited_once_with(
        user_id,
        archived=archived,
        limit=10,
        cursor="current-page",
    )


async def test_create_term(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    mock_term_service: NonCallableMagicMock,
) -> None:
    response = await client.post(
        TERMS_URL,
        headers=auth_headers,
        json=VALID_CREATE,
    )

    assert response.status_code == 201

    assert response.headers["Location"] == TERM_URL
    assert response.headers["ETag"] == '"1"'
    assert response.headers["Cache-Control"] == "no-store"

    assert response.json() == {
        "id": str(TERM_ID),
        "name": "Spring 2027",
        "start_date": "2027-01-11",
        "end_date": "2027-05-07",
        "timezone": "America/Chicago",
        "archived_at": None,
        "version": 1,
        "created_at": "2026-12-30T18:00:00Z",
        "updated_at": "2026-12-30T18:00:00Z",
    }

    mock_term_service.create_term.assert_awaited_once_with(
        user_id,
        TermCreate(
            name="Spring 2027",
            start_date=date(2027, 1, 11),
            end_date=date(2027, 5, 7),
            timezone="America/Chicago",
        ),
    )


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
async def test_get_term_conditional(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    mock_term_service: NonCallableMagicMock,
    etag: str | None,
    expected_status: int,
) -> None:
    headers = auth_headers.copy()

    headers["Origin"] = "http://localhost:5173"

    if etag is not None:
        headers["If-None-Match"] = etag

    response = await client.get(
        TERM_URL,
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
        assert response.json()["id"] == str(TERM_ID)

    mock_term_service.get_term.assert_awaited_once_with(
        user_id,
        TERM_ID,
    )


@pytest.mark.parametrize(
    ("etag", "expected_version"),
    [
        (None, None),
        ('"1"', 1),
    ],
)
async def test_patch_term(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    term_data: TermData,
    mock_term_service: NonCallableMagicMock,
    etag: str | None,
    expected_version: int | None,
) -> None:
    mock_term_service.patch_term.return_value = replace(
        term_data,
        name="Updated Semester",
        version=2,
    )

    headers = auth_headers.copy()

    if etag is not None:
        headers["If-Match"] = etag

    response = await client.patch(
        TERM_URL,
        headers=headers,
        json={
            "name": " Updated Semester ",
        },
    )

    assert response.status_code == 200
    assert response.headers["ETag"] == '"2"'
    assert response.headers["Cache-Control"] == "no-store"

    assert response.json()["name"] == "Updated Semester"
    assert response.json()["version"] == 2

    mock_term_service.patch_term.assert_awaited_once_with(
        user_id,
        TERM_ID,
        {"name": "Updated Semester"},
        expected_version=expected_version,
    )


@pytest.mark.parametrize("hard", [False, True])
async def test_delete_term(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    mock_term_service: NonCallableMagicMock,
    hard: bool,
) -> None:
    response = await client.delete(
        TERM_URL,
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

    mock_term_service.delete_term.assert_awaited_once_with(
        user_id,
        TERM_ID,
        hard=hard,
        expected_version=1,
    )


async def test_delete_term_with_courses(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    user_id: UUID,
    mock_term_service: NonCallableMagicMock,
) -> None:
    mock_term_service.delete_term.side_effect = TermHasCourses()

    response = await client.delete(
        TERM_URL,
        headers={
            **auth_headers,
            "If-Match": '"1"',
        },
        params={"hard": "true"},
    )

    assert_problem(
        response,
        409,
        "term_has_courses",
    )

    assert response.json()["detail"] == (
        "The term cannot be deleted while it contains courses."
    )

    mock_term_service.delete_term.assert_awaited_once_with(
        user_id,
        TERM_ID,
        hard=True,
        expected_version=1,
    )


@pytest.mark.parametrize(
    ("method", "service_method"),
    [
        ("GET", "get_term"),
        ("PATCH", "patch_term"),
        ("DELETE", "delete_term"),
    ],
)
async def test_term_not_found(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_term_service: NonCallableMagicMock,
    method: str,
    service_method: str,
) -> None:
    getattr(
        mock_term_service,
        service_method,
    ).side_effect = TermNotFound()

    response = await client.request(
        method,
        TERM_URL,
        headers={
            **auth_headers,
            "If-None-Match": "*",
        },
        json={} if method == "PATCH" else None,
    )

    assert_problem(
        response,
        404,
        "not_found",
    )


@pytest.mark.parametrize(
    ("method", "service_method"),
    [
        ("PATCH", "patch_term"),
        ("DELETE", "delete_term"),
    ],
)
async def test_term_version_conflict(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_term_service: NonCallableMagicMock,
    method: str,
    service_method: str,
) -> None:
    getattr(
        mock_term_service,
        service_method,
    ).side_effect = TermVersionConflict()

    response = await client.request(
        method,
        TERM_URL,
        headers={
            **auth_headers,
            "If-Match": '"1"',
        },
        json={} if method == "PATCH" else None,
    )

    assert_problem(
        response,
        412,
        "precondition_failed",
    )


@pytest.mark.parametrize(
    "method",
    ["PATCH", "DELETE"],
)
async def test_invalid_if_match_header(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_term_service: NonCallableMagicMock,
    method: str,
) -> None:
    response = await client.request(
        method,
        TERM_URL,
        headers={
            **auth_headers,
            "If-Match": 'W/"1"',
        },
        json={} if method == "PATCH" else None,
    )

    assert_problem(response, 400, "bad_request")

    mock_term_service.patch_term.assert_not_awaited()
    mock_term_service.delete_term.assert_not_awaited()


@pytest.mark.parametrize(
    "method",
    ["PATCH", "DELETE"],
)
async def test_duplicate_if_match_headers(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_term_service: NonCallableMagicMock,
    method: str,
) -> None:
    headers = [
        *auth_headers.items(),
        ("If-Match", '"1"'),
        ("If-Match", '"2"'),
    ]

    response = await client.request(
        method,
        TERM_URL,
        headers=headers,
        json={} if method == "PATCH" else None,
    )

    assert_problem(response, 400, "bad_request")

    mock_term_service.patch_term.assert_not_awaited()
    mock_term_service.delete_term.assert_not_awaited()


async def test_invalid_if_none_match_header(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_term_service: NonCallableMagicMock,
) -> None:
    response = await client.get(
        TERM_URL,
        headers={
            **auth_headers,
            "If-None-Match": "1",
        },
    )

    assert_problem(response, 400, "bad_request")

    mock_term_service.get_term.assert_awaited_once()


@pytest.mark.parametrize(
    ("payload", "pointer"),
    [
        ({"name": None}, "/name"),
        ({"start_date": "2027-02-30"}, "/start_date"),
        ({"timezone": "Invalid/Timezone"}, "/timezone"),
        ({"archived": "true"}, "/archived"),
        ({"user_id": "unauthorized"}, "/user_id"),
    ],
)
async def test_term_patch_validation(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_term_service: NonCallableMagicMock,
    payload: dict[str, object],
    pointer: str,
) -> None:
    response = await client.patch(
        TERM_URL,
        headers=auth_headers,
        json=payload,
    )

    assert_problem(
        response,
        422,
        "validation_error",
    )

    assert pointer in {issue["pointer"] for issue in response.json()["errors"]}

    mock_term_service.patch_term.assert_not_awaited()


@pytest.mark.parametrize(
    ("method", "url", "service_method"),
    [
        ("POST", TERMS_URL, "create_term"),
        ("PATCH", TERM_URL, "patch_term"),
    ],
)
async def test_term_business_validation(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_term_service: NonCallableMagicMock,
    method: str,
    url: str,
    service_method: str,
) -> None:
    getattr(
        mock_term_service,
        service_method,
    ).side_effect = InvalidTermData(
        "end_date",
        "End date must be later than start date.",
    )

    response = await client.request(
        method,
        url,
        headers=auth_headers,
        json=(VALID_CREATE if method == "POST" else {"end_date": "2027-01-01"}),
    )

    assert_problem(
        response,
        422,
        "validation_error",
    )

    assert response.json()["errors"] == [
        {
            "pointer": "/end_date",
            "detail": "End date must be later than start date.",
        }
    ]


@pytest.mark.parametrize("limit", [0, 201])
async def test_invalid_term_list_limit(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_term_service: NonCallableMagicMock,
    limit: int,
) -> None:
    response = await client.get(
        TERMS_URL,
        headers=auth_headers,
        params={"limit": limit},
    )

    assert_problem(
        response,
        422,
        "validation_error",
    )

    mock_term_service.list_terms.assert_not_awaited()


async def test_invalid_term_cursor(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_term_service: NonCallableMagicMock,
) -> None:
    mock_term_service.list_terms.side_effect = InvalidTermQuery("Invalid cursor")

    response = await client.get(
        TERMS_URL,
        headers=auth_headers,
        params={"cursor": "invalid-cursor"},
    )

    assert_problem(
        response,
        400,
        "bad_request",
    )


async def test_term_invalid_token(
    client: httpx.AsyncClient,
    mock_term_service: NonCallableMagicMock,
) -> None:
    response = await client.get(
        TERMS_URL,
        headers={
            "Authorization": "Bearer invalid-token",
        },
    )

    assert_problem(
        response,
        401,
        "unauthorized",
    )

    mock_term_service.list_terms.assert_not_awaited()


async def test_term_authentication_unavailable(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    jwks_status: list[int],
    mock_term_service: NonCallableMagicMock,
) -> None:
    jwks_status[0] = 503

    response = await client.get(
        TERMS_URL,
        headers=auth_headers,
    )

    assert_problem(
        response,
        503,
        "service_unavailable",
    )

    assert "Retry-After" in response.headers

    mock_term_service.list_terms.assert_not_awaited()


async def test_term_internal_error(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_term_service: NonCallableMagicMock,
) -> None:
    mock_term_service.get_term.side_effect = RuntimeError(
        "Sensitive database failure",
    )

    response = await client.get(
        TERM_URL,
        headers=auth_headers,
    )

    assert_problem(
        response,
        500,
        "internal_error",
    )

    assert "Sensitive database failure" not in response.text


async def test_term_malformed_json(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    mock_term_service: NonCallableMagicMock,
) -> None:
    response = await client.post(
        TERMS_URL,
        headers={
            **auth_headers,
            "Content-Type": "application/json",
        },
        content=b'{"name":',
    )

    assert_problem(
        response,
        400,
        "malformed_request",
    )

    mock_term_service.create_term.assert_not_awaited()
