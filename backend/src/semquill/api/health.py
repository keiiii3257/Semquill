from fastapi import APIRouter

router = APIRouter(
    prefix="/health",
    tags=["Health"],
)


@router.get("/live", operation_id="getLiveness")
def liveness() -> dict[str, str]:
    return {"status": "ok"}
