from fastapi import APIRouter, HTTPException

from semquill.api.deps import DatabaseReadiness
from semquill.api.openapi import problem_response_documentation

router = APIRouter(
    prefix="/health",
    tags=["Health"],
)


@router.get("/live", operation_id="getLiveness")
def liveness() -> dict[str, str]:
    return {"status": "ok"}


@router.get(
    "/ready",
    operation_id="getReadiness",
    responses={
        503: problem_response_documentation("Database temporarily unavailable"),
    },
)
async def readiness(
    check: DatabaseReadiness,
) -> dict[str, str]:
    if not await check():
        raise HTTPException(status_code=503)

    return {"status": "ok"}
