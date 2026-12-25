"""Orders: create (safely repeatable), view, and change status."""
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, Field, model_validator

from app.auth import current_user, require_role
from app.dispatch import enqueue
from app.errors import ApiError
from app.events import publish

router = APIRouter(prefix="/api/orders", tags=["orders"])

# The state machine: which status may follow which, and who may do it
TRANSITIONS = {
    ("PLACED", "ACCEPTED"): {"restaurant"},
    ("ACCEPTED", "READY"): {"restaurant"},
    ("READY", "PICKED_UP"): {"rider"},
    ("PICKED_UP", "DELIVERED"): {"rider"},
    # Cancellation rules: never after the food has been picked up
    ("PLACED", "CANCELLED"): {"customer", "restaurant", "admin"},
    ("ACCEPTED", "CANCELLED"): {"restaurant", "admin"},
    ("READY", "CANCELLED"): {"admin"},
}


class Item(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    qty: int = Field(ge=1, le=100)
    price: Decimal = Field(ge=0, le=100000, decimal_places=2)


class NewOrder(BaseModel):
    restaurant_id: int = Field(ge=1)
    items: list[Item] = Field(default_factory=list, max_length=50)
    total: Decimal | None = Field(default=None, ge=0, le=1000000, decimal_places=2)

    @model_validator(mode="after")
    def work_out_total(self):
        if self.items:  # if items are sent, the server adds them up itself
            self.total = sum(item.price * item.qty for item in self.items)
        if self.total is None:
            raise ValueError("Send either items or total")
        return self


class StatusChange(BaseModel):
    status: Literal["ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]


def order_json(row) -> dict:
    return {
        "id": row["id"],
        "status": row["status"],
        "total": float(row["total"]),
        "paid": row["paid"],
        "customer_id": row["customer_id"],
        "restaurant_id": row["restaurant_id"],
        "rider_id": row["rider_id"],
        "created_at": row["created_at"].isoformat(),
    }


def belongs_to(order, user: dict) -> bool:
    if user["role"] == "admin":
        return True
    column = {"customer": "customer_id", "restaurant": "restaurant_id", "rider": "rider_id"}
    return order[column[user["role"]]] == user["id"]


@router.post("", status_code=201)
async def create_order(
    body: NewOrder,
    request: Request,
    response: Response,
    idempotency_key: str = Header(min_length=1, max_length=200),
    user: dict = Depends(require_role("customer")),
):
    pool = request.app.state.pool
    restaurant = await pool.fetchval(
        "SELECT 1 FROM users WHERE id = $1 AND role = 'restaurant'", body.restaurant_id
    )
    if restaurant is None:
        raise ApiError(422, "UNKNOWN_RESTAURANT", "No restaurant with this id")

    # If this customer already used this key, insert nothing
    row = await pool.fetchrow(
        "INSERT INTO orders (customer_id, restaurant_id, total, idempotency_key) "
        "VALUES ($1, $2, $3, $4) "
        "ON CONFLICT (customer_id, idempotency_key) DO NOTHING RETURNING *",
        user["id"], body.restaurant_id, body.total, idempotency_key,
    )
    if row is None:  # a repeat: return the first order instead of making another
        row = await pool.fetchrow(
            "SELECT * FROM orders WHERE customer_id = $1 AND idempotency_key = $2",
            user["id"], idempotency_key,
        )
        if row["restaurant_id"] != body.restaurant_id or row["total"] != body.total:
            raise ApiError(409, "KEY_REUSED", "This Idempotency-Key was used for a different order")
        response.status_code = 200
    return order_json(row)


@router.get("/{order_id}")
async def get_order(order_id: int, request: Request, user: dict = Depends(current_user)):
    row = await request.app.state.pool.fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
    # Same answer for "missing" and "not yours", so ids cannot be probed
    if row is None or not belongs_to(row, user):
        raise ApiError(404, "NOT_FOUND", "Order not found")
    return order_json(row)


async def release_rider(conn, order_id: int, cancelled: bool) -> None:
    """Free the rider's slot when an order ends."""
    offer = await conn.fetchrow(
        "SELECT id, rider_id FROM offers "
        "WHERE order_id = $1 AND status IN ('PENDING', 'ACCEPTED') FOR UPDATE",
        order_id,
    )
    if offer is None:
        return
    await conn.execute(
        "UPDATE riders SET load = load - 1 WHERE user_id = $1 AND load > 0", offer["rider_id"]
    )
    if cancelled:
        await conn.execute("UPDATE offers SET status = 'CANCELLED' WHERE id = $1", offer["id"])


@router.post("/{order_id}/status")
async def change_status(
    order_id: int,
    body: StatusChange,
    request: Request,
    user: dict = Depends(current_user),
):
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            # FOR UPDATE locks this row, so two changes cannot happen at once
            order = await conn.fetchrow("SELECT * FROM orders WHERE id = $1 FOR UPDATE", order_id)
            if order is None or not belongs_to(order, user):
                raise ApiError(404, "NOT_FOUND", "Order not found")

            allowed = TRANSITIONS.get((order["status"], body.status))
            if allowed is None:
                raise ApiError(
                    409, "ILLEGAL_TRANSITION",
                    f"Cannot change from {order['status']} to {body.status}",
                )
            if user["role"] not in allowed:
                raise ApiError(403, "FORBIDDEN", "Your role cannot make this change")
            if body.status == "ACCEPTED" and not order["paid"]:
                raise ApiError(409, "PAYMENT_REQUIRED", "Order is not paid yet")

            order = await conn.fetchrow(
                "UPDATE orders SET status = $2, updated_at = now() WHERE id = $1 RETURNING *",
                order_id, body.status,
            )
            if body.status in ("DELIVERED", "CANCELLED"):
                await release_rider(conn, order_id, body.status == "CANCELLED")
    # Queue only after the change is saved, so the worker is sure to see it
    if body.status == "READY":
        await enqueue(request.app.state.redis, order_id)
    await publish(request.app.state.redis, order_id, order["status"], order["rider_id"])
    return order_json(order)
