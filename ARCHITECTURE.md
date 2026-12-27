# Architecture

```
clients ──HTTP──> FastAPI ──> PostgreSQL  (users, orders, offers: the truth)
   ▲                 │
   │ SSE             ├──────> Redis       (locations, job queue, pub/sub, rate limits)
   └─────────────────┤
                     └──────> Gemini      (words only, from facts we give it)

background tasks in the same process: 4 dispatch workers, 1 event listener
```

**Rule:** PostgreSQL decides who owns what. Redis holds things that are fast-changing or
can be rebuilt.

## Order state machine

```
PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED
```

| Change | Who |
|---|---|
| PLACED → ACCEPTED (only if paid) | restaurant |
| ACCEPTED → READY | restaurant |
| READY → PICKED_UP → DELIVERED | assigned rider |
| PLACED → CANCELLED | customer, restaurant, admin |
| ACCEPTED → CANCELLED | restaurant, admin |
| READY → CANCELLED | admin |

Nothing can be cancelled after pickup. The order row is locked (`SELECT ... FOR UPDATE`)
while it changes.

**Idempotency:** `UNIQUE (customer_id, idempotency_key)` with `ON CONFLICT DO NOTHING`.
A repeat returns the first order (200). The same key with a different order is refused (409).

## Dispatch

1. Marking an order READY adds its id to a Redis sorted set (score = when to look next).
   The HTTP request returns without waiting for a rider.
2. A worker claims a due job with a Lua script, which hides it for 15 s. If the worker dies,
   the job becomes visible again.
3. It asks Redis for online riders within 5 km, nearest first, and offers the order to one.
4. No answer in 30 s: the offer expires and the next rider is asked.
5. No rider free: retry after 3 s, then 15 s, then 10 min; after an hour it waits for a restart.
6. At startup, every READY order without a rider is queued again.

### Batching and surge (`app/assign.py`)
- **Batching:** riders who accepted an order that is not yet picked up are tried first if the two
  restaurants are within 0.5 km and the two customers within 2 km.
  `GET /api/riders/{id}/route` lists the stops: pickups first, then the nearest drop each time.
- **Surge:** recent waiting orders nearby outnumber riders within 5 km. The search widens to
  8 km and the customer gap for batching to 4 km.

Both only change who is asked first. The database rules below still apply. The distances are
chosen values, not tuned on real data, and routes use straight lines, not roads.

### Why two riders cannot get one order
- A worker locks the order row before doing anything with it.
- A partial unique index allows only one PENDING or ACCEPTED offer per order.
- Accept locks the order and the offer, and checks status and expiry again.

### Why a rider cannot exceed capacity
The slot is checked and taken in one statement:
`UPDATE riders SET load = load + 1 WHERE user_id = $1 AND load < capacity`.
A `CHECK` constraint backs it up. The slot is taken when the offer is made, and freed on
expiry, delivery or cancellation.

### Deadlocks
Locks are taken in the order: order, offer, rider. One transaction never locks two riders.
An earlier version did, and the race test caught deadlocks.

**Late accept:** refused with `409 OFFER_EXPIRED`, even if no worker has processed the
expiry yet. A repeated accept of an accepted offer returns 200.

## Rider locations
Each ping writes to Redis only: `GEOADD` for position and a sorted set for last-seen time.
The login token proves identity, so no database query is needed. Riders unseen for 60 s are
removed before each nearest-rider search.

## Live tracking: `GET /api/orders/{id}/track`
Server-Sent Events, chosen over WebSocket because data only flows from server to client.
Send `Authorization: Bearer <token>`.

```
event: status
data: {"order_id": 1, "status": "READY", "rider_id": 7}

event: location
data: {"lat": 13.01, "lng": 80.23, "eta_seconds": 420}
```

Status changes travel through Redis pub/sub, so it works across several server processes.
The stream also re-reads the database about every 15 s in case an event was lost, and ends
at DELIVERED or CANCELLED. A browser's `EventSource` cannot send this header; a web client
would need a fetch-based reader.

ETA = straight-line distance × 1.3 ÷ 20 km/h. Both numbers are assumptions, not measured.
It is `null` if the restaurant or customer has no saved location.

## Payment webhook
- HMAC-SHA256 over `"<t>.<raw body>"`, compared in constant time
- Messages older or newer than 300 s are refused
- Event ids are stored; a replay gets `409 DUPLICATE_EVENT`
- The amount must equal the order total

## AI support
The server picks the order and checks that it belongs to the customer. The model must call
`get_order_facts`, and writes its answer from that result. `status` and `delay_reason` in the
response come from the database and fixed rules, never from the model. If the main model
fails, a second model is tried, then a template. A prompt lowers the risk of an invented
sentence but cannot remove it.

Delay reasons: payment pending or restaurant not accepted (over 2 min), slow kitchen
(over 20 min), no rider (over 2 min), slow pickup (over 10 min), slow travel (over 30 min).

## Rate limits
Fixed window in Redis: login 10 per minute per email, support 10 per minute per customer.
If Redis fails, requests are allowed. Order creation is not limited, so load tests with few
accounts are not blocked. A limit per email also lets someone lock another user out for a minute.

## Scaling and known limits
- Tested with 100 riders and 300 orders; larger loads are not tested.
- API, workers and listener share one free instance. Workers could move to their own process,
  since the queue and locks already support several workers.
- One Redis holds everything. Many more riders would need locations split by city.
- A rider who goes offline after accepting is not replaced automatically.
- If Redis fails just after an order becomes READY, it waits until the next restart.
- When no items are sent, the server trusts the client's total. A real system needs a menu.
- Surge is detected per order from a simple count; there is no surge pricing.

## Next
Reassign orders from riders who drop off, a periodic sweep for unqueued orders, a menu
with server-side prices, and road-based routing.
