from typing import Any

from fastapi import FastAPI

from semquill.api.errors import ProblemDetail

HTTP_METHODS = {
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "options",
    "head",
    "trace",
}


def problem_response_documentation(
    description: str,
) -> dict[str, Any]:
    return {
        "description": description,
        "content": {
            "application/problem+json": {
                "schema": {"$ref": "#/components/schemas/ProblemDetail"}
            }
        },
    }


class SemquillAPI(FastAPI):
    def openapi(self) -> dict[str, Any]:
        document = super().openapi()

        schemas = document.setdefault("components", {}).setdefault("schemas", {})

        problem_schema = ProblemDetail.model_json_schema(
            ref_template="#/components/schemas/{model}"
        )

        definitions = problem_schema.pop("$defs", {})

        schemas.update(definitions)
        schemas["ProblemDetail"] = problem_schema

        for path_item in document.get("paths", {}).values():
            for method, operation in path_item.items():
                if method not in HTTP_METHODS:
                    continue

                responses = operation.setdefault("responses", {})

                responses.setdefault(
                    "500",
                    problem_response_documentation("Unexpected server error"),
                )

                if any(
                    "SupabaseBearer" in requirement
                    for requirement in operation.get("security", [])
                ):
                    unauthorized = responses.setdefault(
                        "401",
                        problem_response_documentation(
                            "Authentication required or access token invalid"
                        ),
                    )

                    unauthorized.setdefault("headers", {}).setdefault(
                        "WWW-Authenticate",
                        {
                            "description": "Bearer authentication challenge",
                            "schema": {"type": "string"},
                        },
                    )

                    unavailable = responses.setdefault(
                        "503",
                        problem_response_documentation(
                            "Authentication service temporarily unavailable"
                        ),
                    )

                    unavailable.setdefault("headers", {}).setdefault(
                        "Retry-After",
                        {
                            "description": "Suggested retry delay in seconds",
                            "schema": {"type": "string"},
                        },
                    )

                default_validation_schema = (
                    responses.get("422", {})
                    .get("content", {})
                    .get("application/json", {})
                    .get("schema", {})
                )

                if default_validation_schema.get("$ref") == (
                    "#/components/schemas/HTTPValidationError"
                ):
                    responses["422"] = problem_response_documentation(
                        "Request validation error"
                    )

                request_content = operation.get("requestBody", {}).get("content", {})

                if "application/json" in request_content:
                    responses.setdefault(
                        "400",
                        problem_response_documentation("Malformed request body"),
                    )

                for response in responses.values():
                    headers = response.setdefault("headers", {})

                    headers.setdefault(
                        "X-Request-ID",
                        {
                            "description": "Request correlation identifier",
                            "schema": {"type": "string"},
                        },
                    )

        return document
