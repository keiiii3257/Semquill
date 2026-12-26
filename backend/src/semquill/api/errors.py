from collections.abc import Mapping, Sequence
from http import HTTPStatus
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException


class ValidationIssue(BaseModel):
    pointer: str
    detail: str


class ProblemDetail(BaseModel):
    type: str
    title: str
    status: int
    detail: str
    instance: str
    code: str
    request_id: str
    errors: list[ValidationIssue] | None = None


HTTP_ERROR_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    412: "precondition_failed",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    429: "rate_limited",
    500: "internal_error",
    503: "service_unavailable",
}


VALIDATION_MESSAGES = {
    "missing": "This field is required.",
    "string_type": "Expected a string.",
    "int_type": "Expected an integer.",
    "int_parsing": "Expected an integer.",
    "float_parsing": "Expected a number.",
    "bool_parsing": "Expected a boolean.",
    "json_invalid": "The request body contains invalid JSON.",
}


def problem_response(
    request: Request,
    *,
    status: int,
    code: str,
    title: str,
    detail: str,
    errors: list[ValidationIssue] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    request_id = str(request.state.request_id)

    problem = ProblemDetail(
        type=f"/problems/{code}",
        title=title,
        status=status,
        detail=detail,
        instance=f"urn:uuid:{uuid4()}",
        code=code,
        request_id=request_id,
        errors=errors,
    )

    return JSONResponse(
        status_code=status,
        content=problem.model_dump(exclude_none=True),
        media_type="application/problem+json",
        headers=headers,
    )


async def handle_http_error(
    request: Request,
    exc: HTTPException,
) -> JSONResponse:
    status = exc.status_code
    code = HTTP_ERROR_CODES.get(status, f"http_{status}")

    try:
        title = HTTPStatus(status).phrase
    except ValueError:
        title = "HTTP Error"

    detail = title

    if status == 404:
        detail = "The requested resource was not found."
    elif status == 503:
        detail = "The service is temporarily unavailable."
    elif status >= 500:
        detail = "An internal server error occurred."

    safe_headers = {
        name: value
        for name, value in (exc.headers or {}).items()
        if name.lower()
        in {
            "allow",
            "www-authenticate",
            "retry-after",
        }
    }

    return problem_response(
        request,
        status=status,
        code=code,
        title=title,
        detail=detail,
        headers=safe_headers,
    )


def json_pointer(location: Sequence[str | int]) -> str:
    if location and location[0] == "body":
        location = location[1:]

    return "".join(
        "/" + str(part).replace("~", "~0").replace("/", "~1") for part in location
    )


async def handle_validation_error(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    issues: list[ValidationIssue] = []

    malformed_json = False

    for error in exc.errors():
        error_type = error["type"]

        if error_type == "json_invalid":
            malformed_json = True
            pointer = ""
        else:
            pointer = json_pointer(error["loc"])

        issues.append(
            ValidationIssue(
                pointer=pointer,
                detail=VALIDATION_MESSAGES.get(
                    error_type,
                    "This field contains an invalid value.",
                ),
            )
        )

    if malformed_json:
        return problem_response(
            request,
            status=400,
            code="malformed_request",
            title="Malformed request",
            detail="The request body could not be parsed.",
            errors=issues,
        )

    return problem_response(
        request,
        status=422,
        code="validation_error",
        title="Validation error",
        detail="One or more request fields are invalid.",
        errors=issues,
    )


def register_error_handlers(app: FastAPI) -> None:
    app.exception_handler(HTTPException)(handle_http_error)

    app.exception_handler(RequestValidationError)(handle_validation_error)
