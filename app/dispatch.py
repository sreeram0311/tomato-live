"""Dispatch: a background worker that finds a rider for every READY order.

The queue is a Redis sorted set: member = order id, score = when to look at it next.
Postgres decides who gets what; the queue only says which orders need attention.
"""
import asyncio
import logging
import os
import time

import asyncpg

from app.assign import (RADIUS_KM, SURGE_RADIUS_KM, batch_first, is_surge, same_route)
from app.locations import nearest_riders

log = logging.getLogger("dispatch")

QUEUE_KEY = "dispatch:queue"
OFFER_SECONDS = int(os.getenv("OFFER_SECONDS", "30"))
RETRY_SECONDS = 3     # no rider free: try again soon
CLAIM_SECONDS = 15    # if a worker dies mid-job, the job comes back after this

# Take one due job and hide it for a while, as a single step inside Redis
CLAIM = """
local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, 1)
if #due == 0 then return false end
redis.call('ZADD', KEYS[1], ARGV[2], due[1])
return due[1]
"""


async def enqueue(redis, order_id: int) -> None:
    await redis.zadd(QUEUE_KEY, {str(order_id): time.time()}, nx=True)


def retry_delay(waiting: float) -> float | None:
    """No rider free. Back off, so an old order cannot keep the database awake all month."""
    if waiting < 120:
        return RETRY_SECONDS
    if waiting < 600:
        return 15
    if waiting < 3600:
        return 600
    return None  # give up; a server restart puts it back in the queue


async def waiting_nearby(conn, lat: float, lng: float) -> int:
    """Recent orders around this spot that still have no rider."""
    return await conn.fetchval(
        "SELECT count(*) FROM orders o JOIN users u ON u.id = o.restaurant_id "
        "WHERE o.status = 'READY' AND o.rider_id IS NULL "
        "AND o.updated_at > now() - interval '10 minutes' "
        "AND u.lat BETWEEN $1 - 0.05 AND $1 + 0.05 AND u.lng BETWEEN $2 - 0.05 AND $2 + 0.05",
        lat, lng,
    )


async def riders_on_same_route(conn, order, nearby: list[int], surge: bool) -> set[int]:
    """Riders who accepted an order, not yet picked up, that goes the same way."""
    rows = await conn.fetch(
        "SELECT o.rider_id, r.lat, r.lng, c.lat AS drop_lat, c.lng AS drop_lng FROM orders o "
        "JOIN users r ON r.id = o.restaurant_id JOIN users c ON c.id = o.customer_id "
        "WHERE o.status = 'READY' AND o.rider_id = ANY($1::bigint[])",
        nearby,
    )
    here, drop = (order["lat"], order["lng"]), (order["drop_lat"], order["drop_lng"])
    return {
        row["rider_id"] for row in rows
        if same_route(here, drop, (row["lat"], row["lng"]),
                      (row["drop_lat"], row["drop_lng"]), surge)
    }


async def dispatch_order(pool, redis, order_id: int) -> float | None:
    """Do the next step for one order. Returns seconds until the next look, or None if done."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            # Lock order: order, then offer, then rider. The same everywhere, to avoid deadlocks
            order = await conn.fetchrow(
                "SELECT o.status, o.rider_id, u.lat, u.lng, c.lat AS drop_lat, c.lng AS drop_lng, "
                "extract(epoch FROM now() - o.updated_at)::float8 AS waiting FROM orders o "
                "JOIN users u ON u.id = o.restaurant_id JOIN users c ON c.id = o.customer_id "
                "WHERE o.id = $1 FOR UPDATE OF o",
                order_id,
            )
            if order is None or order["status"] != "READY" or order["rider_id"] is not None:
                return None

            offer = await conn.fetchrow(
                "SELECT id, rider_id, extract(epoch FROM expires_at - clock_timestamp())::float8 "
                "AS seconds_left FROM offers WHERE order_id = $1 AND status = 'PENDING' FOR UPDATE",
                order_id,
            )
            if offer is not None:
                if offer["seconds_left"] > 0:
                    return offer["seconds_left"]
                await conn.execute("UPDATE offers SET status = 'EXPIRED' WHERE id = $1", offer["id"])
                await conn.execute(
                    "UPDATE riders SET load = load - 1 WHERE user_id = $1 AND load > 0",
                    offer["rider_id"],
                )
                # Stop here and save. One transaction must never lock two riders,
                # or two workers can end up waiting for each other (deadlock)
                return 0

            if order["lat"] is None:
                log.warning("order %s: restaurant has no location", order_id)
                return 60

            nearby = await nearest_riders(redis, order["lat"], order["lng"], RADIUS_KM, limit=200)
            surge = is_surge(await waiting_nearby(conn, order["lat"], order["lng"]), len(nearby))
            if surge:  # look further out for riders
                nearby = await nearest_riders(
                    redis, order["lat"], order["lng"], SURGE_RADIUS_KM, limit=200)
            nearby = batch_first(nearby, await riders_on_same_route(conn, order, nearby, surge))
            # Skip riders who were asked about this order in the last two minutes
            asked = {
                row["rider_id"]
                for row in await conn.fetch(
                    "SELECT rider_id FROM offers WHERE order_id = $1 "
                    "AND created_at > now() - interval '2 minutes'",
                    order_id,
                )
            }
            for rider_id in nearby:
                if rider_id in asked:
                    continue
                # Check capacity and reserve the slot in ONE statement
                reserved = await conn.fetchval(
                    "UPDATE riders SET load = load + 1 "
                    "WHERE user_id = $1 AND load < capacity RETURNING user_id",
                    rider_id,
                )
                if reserved is None:
                    continue
                await conn.execute(
                    "INSERT INTO offers (order_id, rider_id, expires_at) "
                    "VALUES ($1, $2, clock_timestamp() + make_interval(secs => $3))",
                    order_id, rider_id, OFFER_SECONDS,
                )
                return OFFER_SECONDS
            waiting = order["waiting"]
    return retry_delay(waiting)


async def run_worker(pool, redis) -> None:
    """Loop forever. An empty queue means no database queries at all."""
    while True:
        try:
            now = time.time()
            job = await redis.eval(CLAIM, 1, QUEUE_KEY, now, now + CLAIM_SECONDS)
            if not job:
                await asyncio.sleep(0.5)
                continue
            delay = await dispatch_order(pool, redis, int(job))
            if delay is None:
                await redis.zrem(QUEUE_KEY, job)
            else:
                await redis.zadd(QUEUE_KEY, {job: time.time() + delay})
        except asyncio.CancelledError:
            raise
        except asyncpg.UniqueViolationError:
            log.info("another worker already made an offer")
        except Exception:
            log.exception("dispatch failed; will retry")
            await asyncio.sleep(1)


async def recover(pool, redis) -> None:
    """At startup, put every waiting order back in the queue."""
    try:
        rows = await pool.fetch("SELECT id FROM orders WHERE status = 'READY' AND rider_id IS NULL")
        for row in rows:
            await enqueue(redis, row["id"])
    except Exception:
        log.exception("could not recover waiting orders")
