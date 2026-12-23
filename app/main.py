from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from pydantic import BaseModel, Field

from app.db import create_pool


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = await create_pool()  # runs when the server starts
    yield
    await app.state.pool.close()          # runs when the server stops


app = FastAPI(title="Tomato Live", lifespan=lifespan)


class Location(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/health/db")
async def health_db(request: Request):
    value = await request.app.state.pool.fetchval("SELECT 1")
    return {"database": value}