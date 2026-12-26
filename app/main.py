import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse

from app.admin import ensure_admin
from app.auth_routes import router as auth_router
from app.db import create_pool
from app.dispatch import recover, run_worker
from app.errors import add_error_handlers
from app.eval_routes import router as eval_router
from app.events import listen
from app.locations import create_redis
from app.order_routes import router as order_router
from app.payment_routes import router as payment_router
from app.rider_routes import router as rider_router
from app.support_routes import router as support_router
from app.tracking_routes import router as tracking_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = await create_pool()  # runs when the server starts
    app.state.redis = create_redis()
    await ensure_admin(app.state.pool)
    await recover(app.state.pool, app.state.redis)
    # Dispatch runs in the background, never inside a request
    workers = [asyncio.create_task(run_worker(app.state.pool, app.state.redis)) for _ in range(4)]
    workers.append(asyncio.create_task(listen(app.state.redis)))
    yield
    for worker in workers:
        worker.cancel()
    await asyncio.gather(*workers, return_exceptions=True)
    await app.state.redis.aclose()        # runs when the server stops
    await app.state.pool.close()


app = FastAPI(title="Tomato Live", lifespan=lifespan)
add_error_handlers(app)
app.include_router(auth_router)
app.include_router(eval_router)
app.include_router(order_router)
app.include_router(payment_router)
app.include_router(rider_router)
app.include_router(tracking_router)
app.include_router(support_router)


@app.get("/", include_in_schema=False)
async def home():
    return RedirectResponse("/docs")


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/health/db")
async def health_db(request: Request):
    value = await request.app.state.pool.fetchval("SELECT 1")
    return {"database": value}
