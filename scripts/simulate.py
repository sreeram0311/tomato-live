"""Load simulator: many orders and moving riders, then check the dispatch rules.

Usage: python scripts/simulate.py <base-url> [--orders 200] [--riders 100]
"""
import argparse
import asyncio
import hashlib
import hmac
import json
import random
import time
import uuid
from collections import Counter

import httpx

SECRET = "whsec_aiopen_r2_test"  # the public test secret given in the task
CAPACITY = 2

args = argparse.ArgumentParser()
args.add_argument("base")
args.add_argument("--orders", type=int, default=200)
args.add_argument("--riders", type=int, default=100)
args.add_argument("--timeout", type=int, default=600, help="seconds to wait for deliveries")
args = args.parse_args()

accepted = Counter()    # order_id -> how many riders were told "accepted"
active = Counter()      # rider_id -> orders being carried now
delivered: set[int] = set()
errors = Counter()
most_at_once = 0


def bearer(actor):
    return {"Authorization": "Bearer " + actor["token"]}


async def send(client, limit, method, path, **kwargs):
    async with limit:  # do not open hundreds of connections at once
        try:
            response = await client.request(method, path, **kwargs)
        except httpx.HTTPError as error:
            errors[type(error).__name__] += 1
            return None
    if response.status_code >= 500 or response.status_code == 429:
        errors[f"HTTP {response.status_code}"] += 1
    return response


async def place_order(client, limit, customer, restaurant):
    """Customer orders, payment arrives, restaurant accepts and cooks."""
    reply = await send(client, limit, "POST", "/api/orders",
                       json={"restaurant_id": restaurant["id"], "total": 250},
                       headers={**bearer(customer), "Idempotency-Key": str(uuid.uuid4())})
    if reply is None or reply.status_code != 201:
        return None
    order_id = reply.json()["id"]
    raw = json.dumps({"id": f"evt_{uuid.uuid4()}", "type": "payment.succeeded",
                      "data": {"order_id": order_id, "amount": 250}}).encode()
    now = int(time.time())
    digest = hmac.new(SECRET.encode(), f"{now}.".encode() + raw, hashlib.sha256).hexdigest()
    await send(client, limit, "POST", "/api/payments/webhook", content=raw,
               headers={"Content-Type": "application/json", "X-Signature": f"t={now},v1={digest}"})
    for status in ("ACCEPTED", "READY"):
        await send(client, limit, "POST", f"/api/orders/{order_id}/status",
                   json={"status": status}, headers=bearer(restaurant))
    return order_id


async def deliver(client, limit, rider, order_id):
    path = f"/api/orders/{order_id}/status"
    await asyncio.sleep(random.uniform(3, 8))  # travelling to the restaurant
    await send(client, limit, "POST", path, json={"status": "PICKED_UP"}, headers=bearer(rider))
    await asyncio.sleep(random.uniform(3, 8))  # travelling to the customer
    active[rider["id"]] -= 1  # the server frees the slot while handling the next request
    reply = await send(client, limit, "POST", path, json={"status": "DELIVERED"},
                       headers=bearer(rider))
    if reply is not None and reply.status_code == 200:
        delivered.add(order_id)


async def ride(client, limit, rider, spot, ours, stop):
    """One rider: moves, sends a ping every 5 s, takes offers and delivers."""
    global most_at_once
    lat, lng = spot
    jobs = set()
    base = f"/api/riders/{rider['id']}"
    next_ping = 0.0
    while not stop.is_set():
        if time.monotonic() >= next_ping:
            next_ping = time.monotonic() + 5
            lat += random.uniform(-0.0003, 0.0003)
            lng += random.uniform(-0.0003, 0.0003)
            await send(client, limit, "POST", base + "/location",
                       json={"lat": lat, "lng": lng}, headers=bearer(rider))
        reply = await send(client, limit, "GET", base + "/offers", headers=bearer(rider))
        offers = reply.json()["offers"] if reply is not None and reply.status_code == 200 else []
        for offer in offers:
            if offer["order_id"] not in ours:
                continue
            answer = await send(client, limit, "POST",
                                f"{base}/offers/{offer['offer_id']}/accept", headers=bearer(rider))
            if answer is not None and answer.status_code == 200:
                accepted[offer["order_id"]] += 1
                active[rider["id"]] += 1
                most_at_once = max(most_at_once, active[rider["id"]])
                jobs.add(asyncio.create_task(deliver(client, limit, rider, offer["order_id"])))
        await asyncio.sleep(random.uniform(2, 3))
    await asyncio.gather(*jobs)


async def main():
    here = {"lat": random.uniform(10, 25), "lng": random.uniform(74, 84)}
    limit = asyncio.Semaphore(30)
    async with httpx.AsyncClient(base_url=args.base.rstrip("/"), timeout=90) as client:
        reply = await client.post("/api/eval/actors", json={
            "riders": args.riders, "restaurants": 10, "customers": 20,
            "near": here, "rider_capacity": CAPACITY})
        reply.raise_for_status()
        actors = reply.json()
        ours: set[int] = set()
        stop = asyncio.Event()
        started = time.monotonic()
        riders = [
            asyncio.create_task(ride(client, limit, rider,
                (here["lat"] + random.uniform(-0.01, 0.01),
                 here["lng"] + random.uniform(-0.01, 0.01)), ours, stop))
            for rider in actors["riders"]
        ]

        async def one_order():
            order_id = await place_order(client, limit, random.choice(actors["customers"]),
                                         random.choice(actors["restaurants"]))
            if order_id:
                ours.add(order_id)

        await asyncio.gather(*(one_order() for _ in range(args.orders)))
        print(f"{len(ours)} orders created in {time.monotonic() - started:.0f} s")

        while len(delivered) < len(ours) and time.monotonic() - started < args.timeout:
            await asyncio.sleep(5)
            print(f"  accepted {len(accepted)}  delivered {len(delivered)} / {len(ours)}")
        stop.set()
        await asyncio.gather(*riders)

    double = sum(1 for count in accepted.values() if count > 1)
    print(f"\ncreated={len(ours)}/{args.orders} delivered={len(delivered)} "
          f"double_assigned={double} max_orders_per_rider={most_at_once} (limit {CAPACITY})")
    print(f"errors={dict(errors)} time={time.monotonic() - started:.0f}s")
    ok = (len(ours) == args.orders == len(delivered) and double == 0 and most_at_once <= CAPACITY)
    print("PASS" if ok else "FAIL")


if __name__ == "__main__":
    asyncio.run(main())
