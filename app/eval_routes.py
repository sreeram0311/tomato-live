"""Test hook for the judges: creates fake riders, restaurants and customers."""
import os
import random

from dotenv import load_dotenv
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.auth import create_token
from app.errors import ApiError

load_dotenv()

router = APIRouter(prefix="/api/eval", tags=["eval"])


class Point(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class ActorsRequest(BaseModel):
    riders: int = Field(ge=0, le=500)
    restaurants: int = Field(ge=0, le=500)
    customers: int = Field(ge=0, le=500)
    near: Point
    rider_capacity: int = Field(default=2, ge=1, le=10)


async def create_users(conn, role: str, count: int, near: Point) -> list[int]:
    # Spread them randomly within about 1 km of the given point
    lats = [near.lat + random.uniform(-0.01, 0.01) for _ in range(count)]
    lngs = [near.lng + random.uniform(-0.01, 0.01) for _ in range(count)]
    # One query inserts all the rows, which is much faster than one query per row
    rows = await conn.fetch(
        "INSERT INTO users (role, lat, lng) "
        "SELECT $1, t.lat, t.lng FROM unnest($2::float8[], $3::float8[]) AS t(lat, lng) "
        "RETURNING id",
        role, lats, lngs,
    )
    return [row["id"] for row in rows]


@router.post("/actors")
async def create_actors(body: ActorsRequest, request: Request):
    # Off unless the server is told to allow it, because it hands out tokens
    if os.getenv("EVAL_ENABLED", "").lower() != "true":
        raise ApiError(404, "NOT_FOUND", "Not Found")

    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            riders = await create_users(conn, "rider", body.riders, body.near)
            restaurants = await create_users(conn, "restaurant", body.restaurants, body.near)
            customers = await create_users(conn, "customer", body.customers, body.near)
            await conn.execute(
                "INSERT INTO riders (user_id, capacity) SELECT unnest($1::bigint[]), $2",
                riders, body.rider_capacity,
            )

    return {
        "riders": [
            {"id": i, "token": create_token(i, "rider"), "capacity": body.rider_capacity}
            for i in riders
        ],
        "restaurants": [{"id": i, "token": create_token(i, "restaurant")} for i in restaurants],
        "customers": [{"id": i, "token": create_token(i, "customer")} for i in customers],
    }
