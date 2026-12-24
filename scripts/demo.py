"""Try the whole flow. Usage: python scripts/demo.py http://127.0.0.1:8000"""
import hashlib
import hmac
import json
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
SECRET = "whsec_aiopen_r2_test"  # the public test secret given in the task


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
    "near": {"lat": 13.01, "lng": 80.23}, "rider_capacity": 2,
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

show("accept before payment", 409, call(status_path, accept, bearer(restaurant)))
show("forged payment", 401, call("/api/payments/webhook", event, signed(event, "wrong")))
show("real payment", 200, call("/api/payments/webhook", event, signed(event)))
show("same payment again", 409, call("/api/payments/webhook", event, signed(event)))
show("accept after payment", 200, call(status_path, accept, bearer(restaurant)))
show("mark ready", 200, call(status_path, {"status": "READY"}, bearer(restaurant)))