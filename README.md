# Tomato Live

Backend for food order dispatch and live tracking.

- **Live:** https://tomato-live-0xh1.onrender.com
- **API docs:** https://tomato-live-0xh1.onrender.com/docs
- **Design notes:** [ARCHITECTURE.md](ARCHITECTURE.md)

Hosted on a free plan: the first request after a quiet period can take about a minute.

## Stack
Python, FastAPI, PostgreSQL (Neon), Redis (Render Key Value), Server-Sent Events, Gemini API.

## What it does
- JWT login with four roles: customer, restaurant, rider, admin
- Orders with a state machine and safe retries (`Idempotency-Key`)
- Signed payment webhook; a restaurant can accept only a paid order
- Rider locations in Redis GEO; riders silent for 60 s count as offline
- Background dispatch: nearest free rider, 30 s to accept, then the next one
- Batching: a rider already heading the same way is offered the second order first
- Surge: when orders outnumber nearby riders, search wider and allow a longer detour
- Live tracking with rider position, status and ETA
- AI support that answers from real order data, with delay reasons for ops
- Rate limits on login and AI support

## Run it locally
You need Python 3.12, PostgreSQL and Redis.

```
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
psql "<your database url>" -f schema.sql
uvicorn app.main:app --reload
```

Create a `.env` file (never commit it):

| Name | Needed | Meaning |
|---|---|---|
| `DATABASE_URL` | yes | PostgreSQL connection string |
| `JWT_SECRET` | yes | long random text that signs login tokens |
| `REDIS_URL` | no | default `redis://localhost:6379` |
| `PAYMENT_WEBHOOK_SECRET` | for payments | test value from the task: `whsec_aiopen_r2_test` |
| `EVAL_ENABLED` | no | `true` turns on `POST /api/eval/actors` |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | no | admin account created at startup |
| `GEMINI_API_KEY` | no | without it, support answers come from a template |
| `GEMINI_MODEL`, `GEMINI_FALLBACK_MODEL` | no | default `gemini-3.8-flash`, `gemini-3.5-flash-lite` |
| `OFFER_SECONDS` | no | default 30 |

## Try it

```
python scripts/demo.py <base url>                     # one order, start to finish
python scripts/simulate.py <base url> --orders 300    # 100 riders, 300 orders
```

Result on the live free-tier deployment (26 Dec 2026): 300 of 300 orders delivered
in 63 s, 0 double assignments, no rider above capacity 2, no errors counted.
Riders in the simulator "travel" for only a few seconds.

## Tests

```
python -m tests.test_support      # AI flow with a fake model (needs JWT_SECRET)
python -m tests.test_dispatch     # race test: 100 riders, 300 orders, double accepts
```

`test_dispatch` needs `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET`, `EVAL_ENABLED=true` and
`OFFER_SECONDS=2`. **Use a throwaway database: it empties Redis.**

## Main endpoints

| Method and path | Who |
|---|---|
| `POST /api/auth/register`, `/login`, `GET /api/auth/me` | anyone |
| `POST /api/orders` (header `Idempotency-Key`) | customer |
| `GET /api/orders/{id}` | people on that order, admin |
| `POST /api/orders/{id}/status` | depends on the change |
| `GET /api/orders/{id}/track` (SSE) | people on that order, admin |
| `POST /api/riders/{id}/location` | that rider |
| `GET /api/riders/{id}/offers`, `POST .../offers/{offerId}/accept` | that rider |
| `GET /api/riders/{id}/route` | that rider |
| `POST /api/payments/webhook` | signed by the payment provider |
| `POST /api/support/ask` | customer |
| `GET /api/support/delays` | admin |
| `POST /api/eval/actors` | test hook |

Order body: `{"restaurant_id": 1, "items": [{"name": "Dosa", "qty": 2, "price": 60}]}`,
or `"total"` in place of `items`.

Registering a restaurant needs `lat` and `lng`; customers can send them to get an ETA.

Errors always look like `{"error": {"code": "...", "message": "..."}}`.
