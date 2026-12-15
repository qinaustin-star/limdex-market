"""Short-lived browser hints for presentation only. No identity or permission grants."""
from threading import Lock
from time import monotonic


NAMES = ("catalog", "adurite", "credentials")
LIFETIME = 135
_seen = {}
_lock = Lock()


def announce(name):
    if name not in NAMES:
        raise ValueError("Unknown extension")
    with _lock:
        _seen[name] = monotonic()


def connected(name):
    with _lock:
        last = _seen.get(name)
        return last is not None and monotonic() - last < LIFETIME
