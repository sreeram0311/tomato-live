"""Live order events using Redis publish/subscribe.

One listener per server receives every event and hands it to the customers watching
that order, so 1000 watchers still use only one Redis connection.
"""
import asyncio
import json
import logging
from collections import defaultdict

log = logging.getLogger("events")

PREFIX = "order:"
watchers: dict[int, set[asyncio.Queue]] = defaultdict(set)


async def publish(redis, order_id: int, status: str, rider_id: int | None) -> None:
    """Call only after the database change is saved. A lost event must not fail the request."""
    try:
        event = {"order_id": order_id, "status": status, "rider_id": rider_id}
        await redis.publish(f"{PREFIX}{order_id}", json.dumps(event))
    except Exception:
        log.exception("could not publish event")


async def listen(redis) -> None:
    while True:
        try:
            async with redis.pubsub() as pubsub:
                await pubsub.psubscribe(f"{PREFIX}*")
                while True:
                    message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1)
                    if message:
                        event = json.loads(message["data"])
                        for queue in watchers.get(event["order_id"], ()):
                            queue.put_nowait(event)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("event listener failed; reconnecting")
            await asyncio.sleep(1)


def watch(order_id: int) -> asyncio.Queue:
    queue: asyncio.Queue = asyncio.Queue()
    watchers[order_id].add(queue)
    return queue


def unwatch(order_id: int, queue: asyncio.Queue) -> None:
    watchers[order_id].discard(queue)
    if not watchers[order_id]:
        del watchers[order_id]
