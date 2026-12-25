"""
Row ids: UUIDv7 (RFC 9562), as strings.

A v7 id starts with the time it was made, to the millisecond, so new rows land
at the end of a primary-key index instead of at a random page (less index
churn than uuid4), and ids sort in creation order. Python has uuid.uuid7 only
from 3.14 and Postgres has uuidv7() only from 18, so it is made here.

The time in it is readable by anyone who sees the id. That's fine for row ids;
anything that works as a secret (reset links, feed tokens, linking codes, API
keys) keeps using secrets.token_urlsafe.

Ids made before this stay as they were ("u-1a2b...", uuid4): columns are
strings, and rewriting primary keys that other tables, URLs and clients hold
buys nothing.
"""

import os
import threading
import time
import uuid

_lock = threading.Lock()
_last_ms = 0
_counter = 0
_COUNTER_MAX = 0xFFF  # rand_a: 12 bits, used as a counter within one millisecond


def new_uuid() -> uuid.UUID:
    """A UUIDv7, strictly increasing within this process.

    Layout: 48-bit Unix time in ms, version 7, 12-bit counter (RFC 9562
    section 6.2, method 1, seeded at random each millisecond), variant 10,
    62 random bits. If more than ~2000 ids are asked for in one millisecond
    the clock is run a millisecond ahead rather than repeat or go backwards.
    """
    global _last_ms, _counter
    with _lock:
        ms = time.time_ns() // 1_000_000
        if ms > _last_ms:
            _last_ms = ms
            # Start low in the range so the millisecond has room to count.
            _counter = int.from_bytes(os.urandom(2), "big") & 0x7FF
        else:
            _counter += 1
            if _counter > _COUNTER_MAX:
                _last_ms += 1
                _counter = int.from_bytes(os.urandom(2), "big") & 0x7FF
        ms, counter = _last_ms, _counter

    rand_b = int.from_bytes(os.urandom(8), "big") & ((1 << 62) - 1)
    value = (ms & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76
    value |= counter << 64
    value |= 0b10 << 62
    value |= rand_b
    return uuid.UUID(int=value)


def new_id() -> str:
    return str(new_uuid())


def id_time_ms(value: str) -> int:
    """When a v7 id was made (Unix ms). For tests and debugging."""
    u = uuid.UUID(value)
    if u.version != 7:
        raise ValueError("not a UUIDv7")
    return u.int >> 80
