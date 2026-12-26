"""Register, login and 'who am I'."""
from typing import Literal

import asyncpg
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, field_validator

from app.auth import check_password, create_token, current_user, hash_password
from app.errors import ApiError
from app.ratelimit import check_rate

router = APIRouter(prefix="/api/auth", tags=["auth"])

EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class Credentials(BaseModel):
    email: str = Field(pattern=EMAIL_PATTERN, max_length=254)
    password: str = Field(min_length=8, max_length=72)

    @field_validator("email")
    @classmethod
    def lowercase_email(cls, value: str) -> str:
        return value.lower()

    @field_validator("password")
    @classmethod
    def fits_bcrypt(cls, value: str) -> str:
        if len(value.encode()) > 72:  # bcrypt's limit is in bytes
            raise ValueError("Password is too long")
        return value


class Register(Credentials):
    # 'admin' is left out on purpose: nobody can make themselves an admin
    role: Literal["customer", "restaurant", "rider"]


@router.post("/register", status_code=201)
async def register(body: Register, request: Request):
    password_hash = await hash_password(body.password)
    try:
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():  # both inserts happen, or neither
                user_id = await conn.fetchval(
                    "INSERT INTO users (role, email, password_hash) "
                    "VALUES ($1, $2, $3) RETURNING id",
                    body.role, body.email, password_hash,
                )
                if body.role == "rider":
                    await conn.execute("INSERT INTO riders (user_id) VALUES ($1)", user_id)
    except asyncpg.UniqueViolationError:
        raise ApiError(409, "EMAIL_TAKEN", "This email is already registered")
    return {"id": user_id, "role": body.role, "token": create_token(user_id, body.role)}


@router.post("/login")
async def login(body: Credentials, request: Request):
    # Slows down password guessing: 10 tries a minute for one email
    await check_rate(request.app.state.redis, f"login:{body.email}", 10)
    user = await request.app.state.pool.fetchrow(
        "SELECT id, role, password_hash FROM users WHERE email = $1", body.email
    )
    # Same message for both cases, so nobody can discover which emails exist
    if user is None or not await check_password(body.password, user["password_hash"]):
        raise ApiError(401, "BAD_CREDENTIALS", "Wrong email or password")
    return {"id": user["id"], "role": user["role"], "token": create_token(user["id"], user["role"])}


@router.get("/me")
async def me(user: dict = Depends(current_user)):
    return user
