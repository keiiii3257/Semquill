from typing import Any

from fastapi import APIRouter, Response

from semquill.api.deps import (
    CurrentUser,
    ProfileServiceDep,
)
from semquill.api.schemas.profile import (
    ProfilePatch,
    ProfileResponse,
)

router = APIRouter(
    prefix="/me",
    tags=["Profile"],
)

PROFILE_RESPONSE_HEADERS: dict[int | str, dict[str, Any]] = {
    200: {
        "headers": {
            "Cache-Control": {
                "description": ("Prevents storage of personal profile responses."),
                "schema": {
                    "type": "string",
                    "example": "no-store",
                },
            },
        },
    },
}


@router.get(
    "",
    operation_id="getMe",
    response_model=ProfileResponse,
    responses=PROFILE_RESPONSE_HEADERS,
)
async def get_me(
    user: CurrentUser,
    service: ProfileServiceDep,
    response: Response,
) -> ProfileResponse:
    """Retrieve or initialize the authenticated user's profile."""
    profile = await service.get_profile(
        user.user_id,
    )

    response.headers["Cache-Control"] = "no-store"

    return ProfileResponse.model_validate(
        profile,
        from_attributes=True,
    )


@router.patch(
    "",
    operation_id="patchMe",
    response_model=ProfileResponse,
    responses=PROFILE_RESPONSE_HEADERS,
)
async def patch_me(
    patch: ProfilePatch,
    user: CurrentUser,
    service: ProfileServiceDep,
    response: Response,
) -> ProfileResponse:
    """Update the authenticated user's profile settings."""
    profile = await service.patch_profile(
        user.user_id,
        patch.to_update(),
    )

    response.headers["Cache-Control"] = "no-store"

    return ProfileResponse.model_validate(
        profile,
        from_attributes=True,
    )
