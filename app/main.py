from fastapi import FastAPI
from pydantic import BaseModel, Field


app = FastAPI(title="Tomato Live")


class Location(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/debug/location")
async def debug_location(location: Location):
    return location


