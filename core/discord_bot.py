"""Discord bot REST posting: channel-id based, renders components + attachments."""
import json
import hashlib
import threading
import weakref

import requests
from core import rate_limits as rate

API = "https://discord.com/api/v10"
_buckets = {}
_denied = weakref.WeakKeyDictionary()
_lock = threading.RLock()


class DeliveryUnknown(RuntimeError):
    """No delivery acknowledgement; callers must not create a replacement."""
    outcome = "unknown"


class Rejected(requests.HTTPError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Discord notification rejected: HTTP {status}")


def _scopes(key, channel, method):
    bucket = _buckets.get((key, channel, method), ("route", method))
    return [("discord_global", key), ("discord_resource", channel),
            ("discord_bucket", key, channel, bucket)]


def _request(token, channel, payload, files, timeout):
    """One POST at most. Defer known cooldowns without blocking primary sends."""
    key = hashlib.sha256(str(token).encode()).hexdigest()
    channel = str(channel)
    context = (key, channel)
    worker = threading.current_thread()
    with _lock:
        denied = _denied.get(worker, {}).get(context)
        if denied:
            return False, denied, None
        left = max(rate.remaining(scope) for scope in _scopes(key, channel, "POST"))
    if left > 0:
        return False, 429, left
    kwargs = {"headers": {"Authorization": f"Bot {token}"}, "timeout": timeout}
    if files:
        for attachment in files.values():
            if len(attachment) > 1 and hasattr(attachment[1], "seek"):
                attachment[1].seek(0)
        kwargs.update(data={"payload_json": json.dumps(payload)}, files=files)
    else:
        kwargs["json"] = payload
    try:
        r = requests.post(f"{API}/channels/{channel}/messages", **kwargs)
    except requests.RequestException:
        raise DeliveryUnknown("Discord notification delivery unknown; check the channel before retrying") from None
    h = rate.headers_of(getattr(r, "headers", {}))
    try:
        body = r.json()
    except (ValueError, TypeError):
        body = None
    with _lock:
        bucket = h.get("x-ratelimit-bucket")
        if bucket:
            _buckets[(key, channel, "POST")] = bucket
        scopes = _scopes(key, channel, "POST")
        delay, basis = rate.rate_delay("discord", r.status_code, h, body)
        if delay is not None:
            if (isinstance(body, dict) and body.get("global") is True
                    or h.get("x-ratelimit-global", "").lower() == "true"):
                scope = scopes[0]
            elif h.get("x-ratelimit-scope") == "shared":
                scope = scopes[1]
            else:
                scope = scopes[2]
            rate.defer(scope, max(0.25, delay) if r.status_code == 429 else delay)
        if r.status_code in (401, 403):
            _denied.setdefault(worker, {})[context] = r.status_code
    if h.get("cf-mitigated", "").lower() == "challenge":
        raise DeliveryUnknown("Discord request blocked by challenge; no automatic retry")
    if r.status_code == 429:
        # A gateway/unrecognized body is not proof of a safe message rejection.
        safe = isinstance(body, dict) and rate.number(body.get("retry_after")) is not None
        return False, 429, delay if safe and basis != "backoff" else None
    if r.status_code >= 500:
        raise DeliveryUnknown("Discord notification delivery unknown; no automatic retry")
    return 200 <= r.status_code < 300, r.status_code, 0.0


def post(token, channel_id, payload, files=None, timeout=15):
    """Return (ok, status, retry_after); None means an unsafe retry hint."""
    return _request(token, channel_id, payload, files, timeout)
