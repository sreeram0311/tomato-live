"""Race test: many orders and parallel workers must never break the two dispatch rules.

Needs a throwaway Postgres (schema.sql loaded) and Redis. Run:
  OFFER_SECONDS=2 EVAL_ENABLED=true DATABASE_URL=... REDIS_URL=... JWT_SECRET=... \
  python -m tests.test_dispatch
"""
import asyncio
import random

import httpx

from app.main import app

RIDERS, ORDERS, CAPACITY = 100, 300, 2


def auth(actor: dict) -> dict:
    return {"Authorization": "Bearer " + actor["token"]}


async def main() -> None:
    async with app.router.lifespan_context(app):
        pool = app.state.pool
        await app.state.redis.flushdb()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=60) as api:
            actors = (await api.post("/api/eval/actors", json={
                "riders": RIDERS, "restaurants": 5, "customers": 10,
                "near": {"lat": 13.01, "lng": 80.23}, "rider_capacity": CAPACITY,
            })).json()
            riders = actors["riders"]

            async def ping(rider):
                await api.post(f"/api/riders/{rider['id']}/location", headers=auth(rider),
                               json={"lat": 13.01 + random.uniform(-.01, .01), "lng": 80.23})

            await asyncio.gather(*map(ping, riders))

            async def place(n):
                customer = random.choice(actors["customers"])
                restaurant = random.choice(actors["restaurants"])
                order = (await api.post(
                    "/api/orders", json={"restaurant_id": restaurant["id"], "total": 100},
                    headers={**auth(customer), "Idempotency-Key": f"race-{n}-{random.random()}"},
                )).json()
                await pool.execute("UPDATE orders SET paid = true WHERE id = $1", order["id"])
                for status in ("ACCEPTED", "READY"):
                    response = await api.post(f"/api/orders/{order['id']}/status",
                                              json={"status": status}, headers=auth(restaurant))
                    assert response.status_code == 200, response.text

            await asyncio.gather(*map(place, range(ORDERS)))

            async def work(rider):
                offers = (await api.get(f"/api/riders/{rider['id']}/offers",
                                        headers=auth(rider))).json()["offers"]
                for offer in offers:
                    if random.random() < 0.7:  # some riders ignore offers
                        url = f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept"
                        await asyncio.gather(api.post(url, headers=auth(rider)),
                                             api.post(url, headers=auth(rider)))

            for round_number in range(20):
                await asyncio.gather(*map(ping, riders))
                await asyncio.gather(*map(work, riders))
                await asyncio.sleep(1)

            double = await pool.fetchval(
                "SELECT count(*) FROM (SELECT order_id FROM offers WHERE status IN "
                "('PENDING','ACCEPTED') GROUP BY order_id HAVING count(*) > 1) x")
            over = await pool.fetchval("SELECT count(*) FROM riders WHERE load > capacity")
            drift = await pool.fetchval(
                "SELECT count(*) FROM riders r WHERE r.load <> (SELECT count(*) FROM offers f "
                "WHERE f.rider_id = r.user_id AND f.status IN ('PENDING','ACCEPTED'))")
            assigned = await pool.fetchval("SELECT count(*) FROM orders WHERE rider_id IS NOT NULL")
            expired = await pool.fetchval("SELECT count(*) FROM offers WHERE status = 'EXPIRED'")
            print(f"assigned={assigned} expired_offers={expired} "
                  f"double={double} over_capacity={over} load_drift={drift}")
            assert double == over == drift == 0
            assert assigned == RIDERS * CAPACITY, "every free slot should be filled"


if __name__ == "__main__":
    asyncio.run(main())
