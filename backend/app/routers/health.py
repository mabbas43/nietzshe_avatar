from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(prefix="/api", tags=["health"])


class HealthResponse(BaseModel):
    ok: bool


@router.get("/health")
async def health() -> HealthResponse:
    return HealthResponse(ok=True)
