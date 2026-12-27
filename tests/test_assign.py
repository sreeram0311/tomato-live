"""Batching and surge rules."""
from app.assign import batch_first, is_surge, same_route

A, B = (13.000, 80.200), (13.001, 80.200)        # restaurants about 110 m apart
NEAR, FAR = (13.020, 80.220), (13.047, 80.220)   # customers about 3 km apart

assert is_surge(5, 2) and not is_surge(2, 5)
assert same_route(A, NEAR, B, NEAR, surge=False)
assert not same_route(A, NEAR, B, FAR, surge=False)   # detour too long in normal times
assert same_route(A, NEAR, B, FAR, surge=True)        # accepted in a surge
assert not same_route(A, (None, None), B, NEAR, surge=False)
assert batch_first([1, 2, 3], {3}) == [3, 1, 2]
print("assign tests passed")
