"""Live tracking with Server-Sent Events (SSE): the server keeps sending on one request."""
import asyncio
import json
import math
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.auth import current_user
from app.errors import ApiError
from app.events import unwatch, watch
from app.locations import get_location
from app.order_routes import belongs_to

router = APIRouter(prefix="/api/orders", tags=["tracking"])

SPEED_KMH = 20      # assumed city speed of a bike
ROAD_FACTOR = 1.3   # roads are longer than a straight line
FINAL = {"DELIVERED", "CANCELLED"}

ORDER_SQL = (
    "SELECT o.id, o.status, o.rider_id, o.customer_id, o.restaurant_id, "
    "r.lat AS r_lat, r.lng AS r_lng, c.lat AS c_lat, c.lng AS c_lng "
    "FROM orders o JOIN users r ON r.id = o.restaurant_id "
    "JOIN users c ON c.id = o.customer_id WHERE o.id = $1"
)


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Haversine formula: straight-line distance between two points on Earth."""
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(h))


def eta_seconds(status: str, rider: tuple, restaurant: tuple, customer: tuple) -> int | None:
    if None in restaurant or None in customer:
        return None
    if status == "PICKED_UP":
        km = distance_km(rider, customer)
    else:  # rider still has to reach the restaurant first
        km = distance_km(rider, restaurant) + distance_km(restaurant, customer)
    return round(km * ROAD_FACTOR / SPEED_KMH * 3600)


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@router.get("/{order_id}/track")
async def track(order_id: int, request: Request, user: dict = Depends(current_user)):
    pool, redis = request.app.state.pool, request.app.state.redis
    first = await pool.fetchrow(ORDER_SQL, order_id)
    if first is None or not belongs_to(first, user):
        raise ApiError(404, "NOT_FOUND", "Order not found")

    async def stream():
        queue = watch(order_id)  # start listening BEFORE reading, so nothing is missed
        try:
            order = dict(await pool.fetchrow(ORDER_SQL, order_id))
            last_position, last_check, last_sent = None, time.monotonic(), time.monotonic()
            yield sse("status", {"order_id": order_id, "status": order["status"],
                                 "rider_id": order["rider_id"]})
            while order["status"] not in FINAL:
                if order["rider_id"]:
                    position = await get_location(redis, order["rider_id"])
                    if position and position != last_position:
                        last_position, last_sent = position, time.monotonic()
                        yield sse("location", {
                            "lat": position[0], "lng": position[1],
                            "eta_seconds": eta_seconds(
                                order["status"], position,
                                (order["r_lat"], order["r_lng"]),
                                (order["c_lat"], order["c_lng"])),
                        })
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=2)
                except asyncio.TimeoutError:
                    event = None
                if event is None and time.monotonic() - last_check > 15:
                    # Safety net in case an event was lost
                    row = await pool.fetchrow(ORDER_SQL, order_id)
                    last_check = time.monotonic()
                    if (row["status"], row["rider_id"]) != (order["status"], order["rider_id"]):
                        event = {"order_id": order_id, "status": row["status"],
                                 "rider_id": row["rider_id"]}
                if event:
                    order.update(status=event["status"], rider_id=event["rider_id"])
                    last_position, last_sent = None, time.monotonic()  # send a fresh ETA
                    yield sse("status", event)
                elif time.monotonic() - last_sent > 15:
                    last_sent = time.monotonic()
                    yield ": keep-alive\n\n"
        finally:
            unwatch(order_id, queue)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
