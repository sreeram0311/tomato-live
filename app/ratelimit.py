"""Fixed-window rate limiting, counted in Redis so every server shares the count."""
import logging

from app.errors import ApiError

log = logging.getLogger("ratelimit")

# Count this request and start the timer on the first one, as one atomic step
SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return {count, redis.call('TTL', KEYS[1])}
"""


async def check_rate(redis, key: str, limit: int, window: int = 60) -> None:
    try:
        count, ttl = await redis.eval(SCRIPT, 1, f"rate:{key}", window)
    except Exception:
        log.exception("rate limiter unavailable")  # let users in rather than block everyone
        return
    if count > limit:
        wait = max(ttl, 1)
        raise ApiError(429, "RATE_LIMITED", f"Too many requests. Try again in {wait} seconds",
                       headers={"Retry-After": str(wait)})
