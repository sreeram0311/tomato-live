"""Distance between two points on Earth."""
import math


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Haversine formula: straight-line distance."""
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(h))
