"""Rider positions, kept in Redis (fast memory) instead of Postgres."""
import os
import time

import redis.asyncio as redis
from dotenv import load_dotenv

load_dotenv()

GEO_KEY = "riders:geo"    # where each rider is
SEEN_KEY = "riders:seen"  # when each rider last sent a ping
OFFLINE_AFTER = 60        # seconds


def create_redis() -> redis.Redis:
    # A blocking pool makes extra requests wait for a free connection instead of failing
    pool = redis.BlockingConnectionPool.from_url(
        os.getenv("REDIS_URL", "redis://localhost:6379"),
        decode_responses=True,
        socket_timeout=5,
        max_connections=20,
        timeout=10,
    )
    return redis.Redis.from_pool(pool)


async def save_location(r: redis.Redis, rider_id: int, lat: float, lng: float) -> None:
    async with r.pipeline(transaction=True) as pipe:  # both writes in one trip
        pipe.geoadd(GEO_KEY, (lng, lat, rider_id))    # note: longitude comes first
        pipe.zadd(SEEN_KEY, {str(rider_id): time.time()})
        await pipe.execute()


# Runs inside Redis as one step, so a new ping cannot slip in halfway
REMOVE_OFFLINE = """
local old = redis.call('ZRANGEBYSCORE', KEYS[2], '-inf', ARGV[1])
for _, id in ipairs(old) do
  redis.call('ZREM', KEYS[1], id)
  redis.call('ZREM', KEYS[2], id)
end
return #old
"""


async def remove_offline(r: redis.Redis) -> int:
    return await r.eval(REMOVE_OFFLINE, 2, GEO_KEY, SEEN_KEY, time.time() - OFFLINE_AFTER)


async def nearest_riders(r: redis.Redis, lat: float, lng: float, radius_km: float = 5,
                         limit: int = 50) -> list[int]:
    """Online riders within the radius, closest first."""
    await remove_offline(r)
    found = await r.geosearch(
        GEO_KEY, longitude=lng, latitude=lat, radius=radius_km, unit="km",
        sort="ASC", count=limit,
    )
    return [int(rider_id) for rider_id in found]


async def get_location(r: redis.Redis, rider_id: int) -> tuple[float, float] | None:
    seen = await r.zscore(SEEN_KEY, str(rider_id))
    if seen is None or seen < time.time() - OFFLINE_AFTER:
        return None
    position = (await r.geopos(GEO_KEY, rider_id))[0]
    return (position[1], position[0]) if position else None  # (lat, lng)
