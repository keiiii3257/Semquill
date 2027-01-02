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
    CourseServiceDep,
    CurrentUser,
)
from semquill.api.errors import (
    ValidationIssue,
    problem_response,
)
from semquill.api.openapi import problem_response_documentation
from semquill.api.schemas.course import (
    CourseCreateRequest,
    CourseListResponse,
    CoursePatch,
    CourseResponse,
)
from semquill.application.course_types import (
    CourseCodeConflict,
    CourseData,
    CourseNotFound,
    CourseTermArchived,
    CourseTermNotFound,
    CourseVersionConflict,
    InvalidCourseData,
    InvalidCourseQuery,
)

router = APIRouter(
    prefix="/courses",
    tags=["Courses"],
)


REVALIDATE_CACHE_CONTROL = "private, max-age=0, must-revalidate"


ETAG_HEADER: dict[str, Any] = {
    "description": "Current version of the course.",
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
    "description": "URI of the newly created course.",
    "schema": {"type": "string"},
}


def course_response(course: CourseData) -> CourseResponse:
    """Convert application data into an HTTP response model."""
    return CourseResponse.model_validate(
        course,
        from_attributes=True,
    )


def course_validation_problem(
    request: Request,
    error: InvalidCourseData,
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


def course_conflict_problem(
    request: Request,
    error: CourseCodeConflict | CourseTermArchived,
) -> JSONResponse:
    """Translate course-specific state conflicts."""
    if isinstance(error, CourseCodeConflict):
        return problem_response(
            request,
            status=409,
            code="course_code_conflict",
            title="Course code already reserved",
            detail=("The course code is already reserved within the term."),
        )

    return problem_response(
        request,
        status=409,
        code="course_term_archived",
        title="Parent term is archived",
        detail=("Courses cannot be created or moved into archived terms."),
    )


@router.get(
    "",
    operation_id="listCourses",
    response_model=CourseListResponse,
    responses={
        200: {
            "headers": {
                "Cache-Control": CACHE_HEADER,
            },
        },
        400: problem_response_documentation(
            "Invalid pagination cursor",
        ),
        404: problem_response_documentation(
            "Parent term not found",
        ),
    },
)
async def list_courses(
    user: CurrentUser,
    service: CourseServiceDep,
    response: Response,
    term_id: Annotated[UUID | None, Query()] = None,
    archived: Annotated[bool, Query()] = False,
    limit: Annotated[
        int,
        Query(ge=1, le=200),
    ] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> CourseListResponse:
    """List active or archived courses owned by the user."""
    try:
        page = await service.list_courses(
            user.user_id,
            term_id=term_id,
            archived=archived,
            limit=limit,
            cursor=cursor,
        )

    except InvalidCourseQuery:
        raise HTTPException(status_code=400) from None

    except CourseTermNotFound:
        raise HTTPException(status_code=404) from None

    response.headers["Cache-Control"] = "no-store"

    return CourseListResponse(
        data=[course_response(course) for course in page.data],
        next_cursor=page.next_cursor,
    )


@router.post(
    "",
    operation_id="createCourse",
    status_code=201,
    response_model=CourseResponse,
    responses={
        201: {
            "headers": {
                "Location": LOCATION_HEADER,
                "ETag": ETAG_HEADER,
                "Cache-Control": CACHE_HEADER,
            },
        },
        404: problem_response_documentation(
            "Parent term not found",
        ),
        409: problem_response_documentation(
            "Course code conflict or archived parent term",
        ),
        422: problem_response_documentation(
            "Request validation error",
        ),
    },
)
async def create_course(
    body: CourseCreateRequest,
    user: CurrentUser,
    service: CourseServiceDep,
    request: Request,
    response: Response,
) -> CourseResponse | JSONResponse:
    """Create an owned course within an active academic term."""
    try:
        course = await service.create_course(
            user.user_id,
            body.to_create(),
        )

    except CourseTermNotFound:
        raise HTTPException(status_code=404) from None

    except (CourseCodeConflict, CourseTermArchived) as error:
        return course_conflict_problem(
            request,
            error,
        )

    except InvalidCourseData as error:
        return course_validation_problem(
            request,
            error,
        )

    response.headers["Location"] = f"/api/v1/courses/{course.id}"

    response.headers["ETag"] = format_etag(
        course.version,
    )

    response.headers["Cache-Control"] = "no-store"

    return course_response(course)


@router.get(
    "/{course_id}",
    operation_id="getCourse",
    response_model=CourseResponse,
    responses={
        200: {
            "headers": {
                "ETag": ETAG_HEADER,
                "Cache-Control": CACHE_HEADER,
                "Vary": VARY_HEADER,
            },
        },
        304: {
            "description": "Course has not been modified",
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
            "Course not found",
        ),
    },
)
async def get_course(
    course_id: UUID,
    user: CurrentUser,
    service: CourseServiceDep,
    request: Request,
    response: Response,
    if_none_match: Annotated[
        str | None,
        Header(alias="If-None-Match"),
    ] = None,
) -> CourseResponse | Response:
    """Retrieve an owned course with conditional caching."""
    try:
        course = await service.get_course(
            user.user_id,
            course_id,
        )

    except CourseNotFound:
        raise HTTPException(status_code=404) from None

    headers = {
        "ETag": format_etag(course.version),
        "Cache-Control": REVALIDATE_CACHE_CONTROL,
        "Vary": "Authorization",
    }

    conditional_values = request.headers.getlist(
        "If-None-Match",
    )

    if len(conditional_values) > 1:
        if_none_match = ", ".join(conditional_values)

    if matches_if_none_match(
        if_none_match,
        course.version,
    ):
        return Response(
            status_code=304,
            headers=headers,
        )

    response.headers.update(headers)

    return course_response(course)


@router.patch(
    "/{course_id}",
    operation_id="patchCourse",
    response_model=CourseResponse,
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
            "Course or parent term not found",
        ),
        409: problem_response_documentation(
            "Course code conflict or archived destination term",
        ),
        412: problem_response_documentation(
            "Course version precondition failed",
        ),
        422: problem_response_documentation(
            "Request validation error",
        ),
    },
)
async def patch_course(
    course_id: UUID,
    patch: CoursePatch,
    user: CurrentUser,
    service: CourseServiceDep,
    request: Request,
    response: Response,
    expected_version: IfMatchVersion,
) -> CourseResponse | JSONResponse:
    """Partially update an owned course."""
    try:
        course = await service.patch_course(
            user.user_id,
            course_id,
            patch.to_update(),
            expected_version=expected_version,
        )

    except (CourseNotFound, CourseTermNotFound):
        raise HTTPException(status_code=404) from None

    except CourseVersionConflict:
        raise HTTPException(status_code=412) from None

    except (CourseCodeConflict, CourseTermArchived) as error:
        return course_conflict_problem(
            request,
            error,
        )

    except InvalidCourseData as error:
        return course_validation_problem(
            request,
            error,
        )

    response.headers["ETag"] = format_etag(
        course.version,
    )

    response.headers["Cache-Control"] = "no-store"

    return course_response(course)


@router.delete(
    "/{course_id}",
    operation_id="deleteCourse",
    status_code=204,
    response_model=None,
    responses={
        204: {
            "description": "Course archived or logically deleted",
            "headers": {
                "Cache-Control": CACHE_HEADER,
            },
        },
        400: problem_response_documentation(
            "Malformed conditional request",
        ),
        404: problem_response_documentation(
            "Course not found",
        ),
        412: problem_response_documentation(
            "Course version precondition failed",
        ),
    },
)
async def delete_course(
    course_id: UUID,
    user: CurrentUser,
    service: CourseServiceDep,
    expected_version: IfMatchVersion,
    hard: Annotated[bool, Query()] = False,
) -> Response:
    """Archive or logically delete an owned course."""
    try:
        await service.delete_course(
            user.user_id,
            course_id,
            hard=hard,
            expected_version=expected_version,
        )

    except CourseNotFound:
        raise HTTPException(status_code=404) from None

    except CourseVersionConflict:
        raise HTTPException(status_code=412) from None

    return Response(
        status_code=204,
        headers={
            "Cache-Control": "no-store",
        },
    )
