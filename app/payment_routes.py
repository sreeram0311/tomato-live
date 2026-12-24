"""Payment webhook: the payment provider tells us that an order was paid."""
import hashlib
import hmac
import json
import os
import time
from decimal import Decimal

from dotenv import load_dotenv
from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, Field, ValidationError

from app.errors import ApiError

load_dotenv()

router = APIRouter(prefix="/api/payments", tags=["payments"])

MAX_AGE_SECONDS = 300  # older messages are refused


class PaymentData(BaseModel):
    order_id: int
    amount: Decimal


class PaymentEvent(BaseModel):
    id: str = Field(min_length=1, max_length=200)
    type: str
    data: PaymentData


def verify_signature(raw_body: bytes, header: str) -> None:
    secret = os.getenv("PAYMENT_WEBHOOK_SECRET")
    if not secret:
        raise ApiError(503, "NOT_CONFIGURED", "Payments are not set up")
    try:
        parts = dict(part.split("=", 1) for part in header.split(","))
        timestamp, received = int(parts["t"]), parts["v1"]
    except (ValueError, KeyError):
        raise ApiError(401, "BAD_SIGNATURE", "Signature header is not valid")

    message = f"{timestamp}.".encode() + raw_body
    expected = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    # compare_digest takes the same time whether the guess is close or not
    if not hmac.compare_digest(expected.encode(), received.encode()):
        raise ApiError(401, "BAD_SIGNATURE", "Signature does not match")
    if abs(time.time() - timestamp) > MAX_AGE_SECONDS:
        raise ApiError(401, "STALE_SIGNATURE", "Message is too old")


@router.post("/webhook")
async def payment_webhook(request: Request, x_signature: str = Header(default="")):
    raw_body = await request.body()  # the exact bytes that were signed
    verify_signature(raw_body, x_signature)

    try:
        event = PaymentEvent.model_validate(json.loads(raw_body, parse_float=Decimal))
    except (ValueError, ValidationError):
        raise ApiError(422, "VALIDATION_ERROR", "Invalid payment event")
    if event.type != "payment.succeeded":
        return {"status": "ignored"}

    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():  # any error below undoes everything
            order = await conn.fetchrow(
                "SELECT total, status FROM orders WHERE id = $1 FOR UPDATE", event.data.order_id
            )
            if order is None:
                raise ApiError(404, "NOT_FOUND", "Order not found")
            if event.data.amount != order["total"]:
                raise ApiError(422, "AMOUNT_MISMATCH", "Amount does not match the order total")
            if order["status"] == "CANCELLED":
                raise ApiError(409, "ORDER_CANCELLED", "Order is cancelled; refund needed")

            first_time = await conn.fetchval(
                "INSERT INTO payment_events (id, order_id) VALUES ($1, $2) "
                "ON CONFLICT (id) DO NOTHING RETURNING id",
                event.id, event.data.order_id,
            )
            if first_time is None:
                raise ApiError(409, "DUPLICATE_EVENT", "This payment was already processed")
            await conn.execute(
                "UPDATE orders SET paid = true, updated_at = now() WHERE id = $1",
                event.data.order_id,
            )
    return {"status": "ok"}
