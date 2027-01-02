from typing import Annotated, Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.responses import JSONResponse

from semquill.api.conditional import (
    IfMatchVersion,
    format_etag,
    matches_if_none_match,
)
from semquill.api.deps import (
    CurrentUser,
    TermServiceDep,
)
from semquill.api.errors import (
    ValidationIssue,
    problem_response,
)
from semquill.api.openapi import problem_response_documentation
from semquill.api.schemas.term import (
    TermCreateRequest,
    TermListResponse,
    TermPatch,
    TermResponse,
)
from semquill.application.term_types import (
    InvalidTermData,
    InvalidTermQuery,
    TermData,
    TermHasCourses,
    TermNotFound,
    TermVersionConflict,
)

router = APIRouter(
    prefix="/terms",
    tags=["Terms"],
)


REVALIDATE_CACHE_CONTROL = "private, max-age=0, must-revalidate"


ETAG_HEADER: dict[str, Any] = {
    "description": "Current version of the term.",
    "schema": {
        "type": "string",
        "example": '"1"',
    },
}

CACHE_HEADER: dict[str, Any] = {
    "description": "Response caching policy.",
    "schema": {"type": "string"},
}

VARY_HEADER: dict[str, Any] = {
    "description": "Request headers affecting the representation.",
    "schema": {
        "type": "string",
        "example": "Authorization",
    },
}

LOCATION_HEADER: dict[str, Any] = {
    "description": "URI of the newly created term.",
    "schema": {"type": "string"},
}


def term_response(term: TermData) -> TermResponse:
    """Convert application data into an HTTP response model."""
    return TermResponse.model_validate(
        term,
        from_attributes=True,
    )


def term_validation_problem(
    request: Request,
    error: InvalidTermData,
) -> JSONResponse:
    """Translate application validation failures."""
    return problem_response(
        request,
        status=422,
        code="validation_error",
        title="Validation error",
        detail="One or more request fields are invalid.",
        errors=[
            ValidationIssue(
                pointer=f"/{error.field_name}",
                detail=error.detail,
            )
        ],
    )


@router.get(
    "",
    operation_id="listTerms",
    response_model=TermListResponse,
    responses={
        200: {
            "headers": {
                "Cache-Control": CACHE_HEADER,
            },
        },
        400: problem_response_documentation(
            "Invalid pagination cursor",
        ),
    },
)
async def list_terms(
    user: CurrentUser,
    service: TermServiceDep,
    response: Response,
    archived: Annotated[bool, Query()] = False,
    limit: Annotated[
        int,
        Query(ge=1, le=200),
    ] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> TermListResponse:
    """List active or archived terms owned by the user."""
    try:
        page = await service.list_terms(
            user.user_id,
            archived=archived,
            limit=limit,
            cursor=cursor,
        )

    except InvalidTermQuery:
        raise HTTPException(status_code=400) from None

    response.headers["Cache-Control"] = "no-store"

    return TermListResponse(
        data=[term_response(term) for term in page.data],
        next_cursor=page.next_cursor,
    )


@router.post(
    "",
    operation_id="createTerm",
    status_code=201,
    response_model=TermResponse,
    responses={
        201: {
            "headers": {
                "Location": LOCATION_HEADER,
                "ETag": ETAG_HEADER,
                "Cache-Control": CACHE_HEADER,
            },
        },
        422: problem_response_documentation(
            "Request validation error",
        ),
    },
)
async def create_term(
    body: TermCreateRequest,
    user: CurrentUser,
    service: TermServiceDep,
    request: Request,
    response: Response,
) -> TermResponse | JSONResponse:
    """Create an owned academic term."""
    try:
        term = await service.create_term(
            user.user_id,
            body.to_create(),
        )

    except InvalidTermData as error:
        return term_validation_problem(
            request,
            error,
        )

    response.headers["Location"] = f"/api/v1/terms/{term.id}"

    response.headers["ETag"] = format_etag(
        term.version,
    )

    response.headers["Cache-Control"] = "no-store"

    return term_response(term)


@router.get(
    "/{term_id}",
    operation_id="getTerm",
    response_model=TermResponse,
    responses={
        200: {
            "headers": {
                "ETag": ETAG_HEADER,
                "Cache-Control": CACHE_HEADER,
                "Vary": VARY_HEADER,
            },
        },
        304: {
            "description": "Term has not been modified",
            "headers": {
                "ETag": ETAG_HEADER,
                "Cache-Control": CACHE_HEADER,
                "Vary": VARY_HEADER,
            },
        },
        400: problem_response_documentation(
            "Malformed conditional request",
        ),
        404: problem_response_documentation(
            "Term not found",
        ),
    },
)
async def get_term(
    term_id: UUID,
    user: CurrentUser,
    service: TermServiceDep,
    request: Request,
    response: Response,
    if_none_match: Annotated[
        str | None,
        Header(alias="If-None-Match"),
    ] = None,
) -> TermResponse | Response:
    """Retrieve an owned term with conditional caching."""
    try:
        term = await service.get_term(
            user.user_id,
            term_id,
        )

    except TermNotFound:
        raise HTTPException(status_code=404) from None

    headers = {
        "ETag": format_etag(term.version),
        "Cache-Control": REVALIDATE_CACHE_CONTROL,
        "Vary": "Authorization",
    }

    conditional_values = request.headers.getlist("If-None-Match")

    if len(conditional_values) > 1:
        if_none_match = ", ".join(conditional_values)

    if matches_if_none_match(
        if_none_match,
        term.version,
    ):
        return Response(
            status_code=304,
            headers=headers,
        )

    response.headers.update(headers)

    return term_response(term)


@router.patch(
    "/{term_id}",
    operation_id="patchTerm",
    response_model=TermResponse,
    responses={
        200: {
            "headers": {
                "ETag": ETAG_HEADER,
                "Cache-Control": CACHE_HEADER,
            },
        },
        400: problem_response_documentation(
            "Malformed conditional request",
        ),
        404: problem_response_documentation(
            "Term not found",
        ),
        412: problem_response_documentation(
            "Term version precondition failed",
        ),
        422: problem_response_documentation(
            "Request validation error",
        ),
    },
)
async def patch_term(
    term_id: UUID,
    patch: TermPatch,
    user: CurrentUser,
    service: TermServiceDep,
    request: Request,
    response: Response,
    expected_version: IfMatchVersion,
) -> TermResponse | JSONResponse:
    """Partially update an owned term."""
    try:
        term = await service.patch_term(
            user.user_id,
            term_id,
            patch.to_update(),
            expected_version=expected_version,
        )

    except TermNotFound:
        raise HTTPException(status_code=404) from None

    except TermVersionConflict:
        raise HTTPException(status_code=412) from None

    except InvalidTermData as error:
        return term_validation_problem(
            request,
            error,
        )

    response.headers["ETag"] = format_etag(
        term.version,
    )

    response.headers["Cache-Control"] = "no-store"

    return term_response(term)


@router.delete(
    "/{term_id}",
    operation_id="deleteTerm",
    status_code=204,
    response_model=None,
    responses={
        204: {
            "description": "Term archived or logically deleted",
            "headers": {
                "Cache-Control": CACHE_HEADER,
            },
        },
        400: problem_response_documentation(
            "Malformed conditional request",
        ),
        404: problem_response_documentation(
            "Term not found",
        ),
        409: problem_response_documentation(
            "Term contains non-deleted courses",
        ),
        412: problem_response_documentation(
            "Term version precondition failed",
        ),
    },
)
async def delete_term(
    request: Request,
    term_id: UUID,
    user: CurrentUser,
    service: TermServiceDep,
    expected_version: IfMatchVersion,
    hard: Annotated[bool, Query()] = False,
) -> Response:
    """Archive or logically delete an owned term."""
    try:
        await service.delete_term(
            user.user_id,
            term_id,
            hard=hard,
            expected_version=expected_version,
        )

    except TermNotFound:
        raise HTTPException(status_code=404) from None

    except TermVersionConflict:
        raise HTTPException(status_code=412) from None

    except TermHasCourses:
        return problem_response(
            request,
            status=409,
            code="term_has_courses",
            title="Term contains courses",
            detail=("The term cannot be deleted while it contains courses."),
        )

    return Response(
        status_code=204,
        headers={
            "Cache-Control": "no-store",
        },
    )
