"""Endpoints used by riders."""
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.auth import require_role
from app.errors import ApiError
from app.events import publish
from app.geo import distance_km
from app.locations import get_location, save_location

router = APIRouter(prefix="/api/riders", tags=["riders"])


class Ping(BaseModel):
    lat: float = Field(ge=-85, le=85)  # Redis cannot store positions near the poles
    lng: float = Field(ge=-180, le=180)


def only_self(rider_id: int, user: dict) -> None:
    if user["id"] != rider_id:
        raise ApiError(403, "FORBIDDEN", "You can only act as yourself")


@router.post("/{rider_id}/location")
async def update_location(
    rider_id: int,
    body: Ping,
    request: Request,
    user: dict = Depends(require_role("rider")),
):
    only_self(rider_id, user)
    # No Postgres query here: the token already proves who this is
    await save_location(request.app.state.redis, rider_id, body.lat, body.lng)
    return {"status": "ok"}


@router.get("/{rider_id}/offers")
async def list_offers(
    rider_id: int, request: Request, user: dict = Depends(require_role("rider"))
):
    only_self(rider_id, user)
    rows = await request.app.state.pool.fetch(
        "SELECT id, order_id FROM offers WHERE rider_id = $1 AND status = 'PENDING' "
        "AND expires_at > clock_timestamp() ORDER BY id",
        rider_id,
    )
    return {"offers": [{"offer_id": r["id"], "order_id": r["order_id"]} for r in rows]}


@router.post("/{rider_id}/offers/{offer_id}/accept")
async def accept_offer(
    rider_id: int,
    offer_id: int,
    request: Request,
    user: dict = Depends(require_role("rider")),
):
    only_self(rider_id, user)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            order_id = await conn.fetchval(
                "SELECT order_id FROM offers WHERE id = $1 AND rider_id = $2", offer_id, rider_id
            )
            if order_id is None:
                raise ApiError(404, "NOT_FOUND", "Offer not found")
            order = await conn.fetchrow(
                "SELECT status, rider_id FROM orders WHERE id = $1 FOR UPDATE", order_id
            )
            offer = await conn.fetchrow(
                "SELECT status, expires_at > clock_timestamp() AS in_time "
                "FROM offers WHERE id = $1 FOR UPDATE",
                offer_id,
            )
            if offer["status"] == "ACCEPTED":  # a repeated tap is harmless
                return {"status": "accepted", "order_id": order_id}
            # Checked here too, so a late accept fails even if the worker has not run yet
            if offer["status"] != "PENDING" or not offer["in_time"]:
                raise ApiError(409, "OFFER_EXPIRED", "This offer is no longer available")
            if order["status"] != "READY" or order["rider_id"] is not None:
                raise ApiError(409, "OFFER_EXPIRED", "This order no longer needs a rider")

            await conn.execute("UPDATE offers SET status = 'ACCEPTED' WHERE id = $1", offer_id)
            await conn.execute(
                "UPDATE orders SET rider_id = $2, updated_at = now() WHERE id = $1",
                order_id, rider_id,
            )
    await publish(request.app.state.redis, order_id, "READY", rider_id)
    return {"status": "accepted", "order_id": order_id}


@router.get("/{rider_id}/route")
async def rider_route(
    rider_id: int, request: Request, user: dict = Depends(require_role("rider"))
):
    """The rider's stops in visiting order: all pickups first, then the nearest drop next."""
    only_self(rider_id, user)
    rows = await request.app.state.pool.fetch(
        "SELECT o.id, o.status, r.lat, r.lng, c.lat AS drop_lat, c.lng AS drop_lng FROM orders o "
        "JOIN users r ON r.id = o.restaurant_id JOIN users c ON c.id = o.customer_id "
        "WHERE o.rider_id = $1 AND o.status IN ('READY', 'PICKED_UP') ORDER BY o.id",
        rider_id,
    )
    here = await get_location(request.app.state.redis, rider_id)
    stops = [{"type": "pickup", "order_id": r["id"], "lat": r["lat"], "lng": r["lng"]}
             for r in rows if r["status"] == "READY"]
    if stops:
        here = (stops[-1]["lat"], stops[-1]["lng"])
    drops = [{"type": "drop", "order_id": r["id"], "lat": r["drop_lat"], "lng": r["drop_lng"]}
             for r in rows]
    while drops:
        best = drops[0]
        if here and None not in here:
            known = [d for d in drops if d["lat"] is not None]
            if known:
                best = min(known, key=lambda d: distance_km(here, (d["lat"], d["lng"])))
        drops.remove(best)
        stops.append(best)
        if best["lat"] is not None:
            here = (best["lat"], best["lng"])
    return {"batched": len(rows) > 1, "stops": stops}
