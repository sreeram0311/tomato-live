"""Try the whole flow. Usage: python scripts/demo.py http://127.0.0.1:8000"""
import hashlib
import hmac
import json
import random
import sys
import threading
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
SECRET = "whsec_aiopen_r2_test"  # the public test secret given in the task
# A new spot each run, so riders left over from earlier runs are not nearby
HERE = {"lat": random.uniform(10, 25), "lng": random.uniform(74, 84)}


def call(path, body, headers=None):
    raw = json.dumps(body).encode()
    request = urllib.request.Request(
        BASE + path, data=raw, headers={"Content-Type": "application/json", **(headers or {})}
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def signed(body, secret=SECRET):
    now = int(time.time())
    message = f"{now}.".encode() + json.dumps(body).encode()
    digest = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return {"X-Signature": f"t={now},v1={digest}"}


def bearer(actor):
    return {"Authorization": "Bearer " + actor["token"]}


def show(step, expected, result):
    status, body = result
    mark = "PASS" if status == expected else "FAIL"
    detail = body.get("error", {}).get("code") or body.get("status", "")
    print(f"{mark}  {step:<28} {status} {detail}")
    return body


_, actors = call("/api/eval/actors", {
    "riders": 1, "restaurants": 1, "customers": 1,
    "near": HERE, "rider_capacity": 5,  # room for older waiting orders too
})
customer, restaurant = actors["customers"][0], actors["restaurants"][0]

order = show("create order", 201, call(
    "/api/orders", {"restaurant_id": restaurant["id"], "total": 250},
    {**bearer(customer), "Idempotency-Key": str(time.time())},
))
status_path = f"/api/orders/{order['id']}/status"
accept = {"status": "ACCEPTED"}
event = {"id": f"evt_{time.time()}", "type": "payment.succeeded",
         "data": {"order_id": order["id"], "amount": 250}}

events = []  # what the customer sees on the live tracking stream


def watch_order():
    url = f"{BASE}/api/orders/{order['id']}/track"
    with urllib.request.urlopen(urllib.request.Request(url, headers=bearer(customer)), timeout=90) as stream:
        for line in stream:
            events.append(line.decode().strip())


tracker = threading.Thread(target=watch_order, daemon=True)
tracker.start()
for _ in range(100):  # wait (max 10 s) until the stream is connected, then start acting
    if events:
        break
    time.sleep(0.1)
print(f"      stream connected: {'yes' if events else 'NO'}")

show("accept before payment", 409, call(status_path, accept, bearer(restaurant)))
show("forged payment", 401, call("/api/payments/webhook", event, signed(event, "wrong")))
show("real payment", 200, call("/api/payments/webhook", event, signed(event)))
show("same payment again", 409, call("/api/payments/webhook", event, signed(event)))
show("accept after payment", 200, call(status_path, accept, bearer(restaurant)))
show("mark ready", 200, call(status_path, {"status": "READY"}, bearer(restaurant)))

# Dispatch: the rider was not online at READY time, so the worker keeps retrying
rider = actors["riders"][0]
show("rider location ping", 200, call(
    f"/api/riders/{rider['id']}/location", HERE, bearer(rider)))

offers = []
for _ in range(20):
    time.sleep(1)
    url = f"{BASE}/api/riders/{rider['id']}/offers"
    with urllib.request.urlopen(urllib.request.Request(url, headers=bearer(rider))) as response:
        offers = json.load(response)["offers"]
    # Older waiting orders may be offered too, so keep only the offer for OUR order
    offers = [offer for offer in offers if offer["order_id"] == order["id"]]
    if offers:
        break

if offers:
    accept_path = f"/api/riders/{rider['id']}/offers/{offers[0]['offer_id']}/accept"
    show("rider accepts offer", 200, call(accept_path, {}, bearer(rider)))
    show("picked up", 200, call(status_path, {"status": "PICKED_UP"}, bearer(rider)))
    show("delivered", 200, call(status_path, {"status": "DELIVERED"}, bearer(rider)))
else:
    print("FAIL  no offer arrived in 20 seconds")

tracker.join(timeout=20)
seen = " ".join(events)
ok = all(word in seen for word in ("ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "eta_seconds"))
print(f"{'PASS' if ok else 'FAIL'}  live tracking: status and ETA events")
if not ok:
    print("      stream sent:", [line for line in events if line.startswith(("event:", "data:"))])

reply = show("AI support answer", 200, call(
    "/api/support/ask", {"question": "Where is my order?", "order_id": order["id"]},
    bearer(customer)))
print(f"      [{reply.get('source')}] {reply.get('answer')}")
