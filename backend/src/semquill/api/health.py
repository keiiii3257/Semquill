from fastapi import APIRouter

router = APIRouter(
    prefix="/health",
    tags=["Health"],
)


@router.get("/live")
def liveness() -> dict[str, str]:
    return {"status": "ok"}
