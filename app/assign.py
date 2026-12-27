"""Who to ask first: batching and surge rules.

These only choose the ORDER in which riders are tried. Capacity and "one rider per order"
are still enforced by the database in dispatch.py.
"""
from app.geo import distance_km

RADIUS_KM = 5
SURGE_RADIUS_KM = 8
PICKUP_GAP_KM = 0.5      # the two restaurants must be this close
DROP_GAP_KM = 2          # ...and the two customers this close
SURGE_DROP_GAP_KM = 4    # in a surge we accept a longer detour


def is_surge(waiting_orders: int, riders_nearby: int) -> bool:
    """More orders waiting than riders around to take them."""
    return waiting_orders > riders_nearby


def same_route(pickup, drop, other_pickup, other_drop, surge: bool) -> bool:
    if None in (*pickup, *drop, *other_pickup, *other_drop):
        return False
    limit = SURGE_DROP_GAP_KM if surge else DROP_GAP_KM
    return (distance_km(pickup, other_pickup) <= PICKUP_GAP_KM
            and distance_km(drop, other_drop) <= limit)


def batch_first(nearby: list[int], batchable: set[int]) -> list[int]:
    """Riders already going the same way come first; each group stays nearest-first."""
    return ([r for r in nearby if r in batchable]
            + [r for r in nearby if r not in batchable])
