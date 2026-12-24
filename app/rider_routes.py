"""Endpoints used by riders."""
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.auth import require_role
from app.errors import ApiError
from app.locations import save_location

router = APIRouter(prefix="/api/riders", tags=["riders"])


class Ping(BaseModel):
    lat: float = Field(ge=-85, le=85)  # Redis cannot store positions near the poles
    lng: float = Field(ge=-180, le=180)


@router.post("/{rider_id}/location")
async def update_location(
    rider_id: int,
    body: Ping,
    request: Request,
    user: dict = Depends(require_role("rider")),
):
    if user["id"] != rider_id:
        raise ApiError(403, "FORBIDDEN", "You can only update your own location")
    # No Postgres query here: the token already proves who this is
    await save_location(request.app.state.redis, rider_id, body.lat, body.lng)
    return {"status": "ok"}