"""Customer support questions and the delay report for operations."""
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.auth import require_role
from app.errors import ApiError
from app.locations import get_location
from app.ratelimit import check_rate
from app.support import ask_model, delay_reason, template_answer
from app.tracking_routes import eta_seconds

router = APIRouter(prefix="/api/support", tags=["support"])

SQL = (
    "SELECT o.id, o.status, o.paid, o.rider_id, o.customer_id, "
    "extract(epoch FROM now() - o.updated_at)::float8 AS in_stage, "
    "r.lat AS r_lat, r.lng AS r_lng, c.lat AS c_lat, c.lng AS c_lng "
    "FROM orders o JOIN users r ON r.id = o.restaurant_id "
    "JOIN users c ON c.id = o.customer_id "
)


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    order_id: int | None = None


async def order_facts(order, redis) -> dict:
    eta = None
    if order["rider_id"] and order["status"] in ("READY", "PICKED_UP"):
        position = await get_location(redis, order["rider_id"])
        if position:
            seconds = eta_seconds(order["status"], position,
                                  (order["r_lat"], order["r_lng"]), (order["c_lat"], order["c_lng"]))
            eta = None if seconds is None else max(1, round(seconds / 60))
    return {
        "order_id": order["id"],
        "status": order["status"],
        "paid": order["paid"],
        "rider_assigned": order["rider_id"] is not None,
        "minutes_in_current_status": round(order["in_stage"] / 60),
        "delay_reason": delay_reason(order["status"], order["paid"],
                                     order["rider_id"] is not None, order["in_stage"]),
        "eta_minutes": eta,
    }


@router.post("/ask")
async def ask(body: Question, request: Request, user: dict = Depends(require_role("customer"))):
    # Each question can cost an AI call, so limit them per customer
    await check_rate(request.app.state.redis, f"support:{user['id']}", 10)
    pool = request.app.state.pool
    # The server picks the order, and only from this customer's own orders
    if body.order_id is None:
        order = await pool.fetchrow(
            SQL + "WHERE o.customer_id = $1 ORDER BY o.id DESC LIMIT 1", user["id"])
        if order is None:
            return {"answer": "You do not have any orders yet.", "order_id": None,
                    "status": None, "delay_reason": None, "source": "template"}
    else:
        order = await pool.fetchrow(SQL + "WHERE o.id = $1", body.order_id)
        if order is None or order["customer_id"] != user["id"]:
            raise ApiError(404, "NOT_FOUND", "Order not found")

    facts = await order_facts(order, request.app.state.redis)
    answer = await ask_model(body.question, facts)
    return {
        "answer": answer or template_answer(facts),
        "order_id": facts["order_id"],
        "status": facts["status"],  # always from the database, never from the AI
        "delay_reason": facts["delay_reason"],
        "source": "llm" if answer else "template",
    }


@router.get("/delays")
async def delays(request: Request, user: dict = Depends(require_role("admin"))):
    rows = await request.app.state.pool.fetch(
        SQL + "WHERE o.status NOT IN ('DELIVERED', 'CANCELLED') ORDER BY o.id DESC LIMIT 200")
    found = [
        {"order_id": row["id"], "status": row["status"], "delay_reason": reason}
        for row in rows
        if (reason := delay_reason(row["status"], row["paid"],
                                   row["rider_id"] is not None, row["in_stage"]))
    ]
    counts: dict[str, int] = {}
    for item in found:
        counts[item["delay_reason"]] = counts.get(item["delay_reason"], 0) + 1
    return {"counts": counts, "orders": found}
