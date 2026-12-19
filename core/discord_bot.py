"""Discord channel notifications via an authorized webhook or a legacy bot."""
import json
import hashlib
import re
import threading
import weakref

import requests
from core import discord_connect, rate_limits as rate
from core.discord_vault import VaultError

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
    # Incoming webhooks have no Authorization header. Discord applies
    # their global limit to the IP, across all webhook destinations.
    identity = "incoming-webhooks" if key.startswith("hook:") else key
    return [("discord_global", identity), ("discord_resource", channel),
            ("discord_bucket", key, channel, bucket)]


def _request(token, channel, payload, files, timeout, *, receipt=None):
    """One POST at most. Defer known cooldowns without blocking primary sends."""
    channel = str(channel)
    hook = str(token).startswith(discord_connect.PREFIX)
    if hook:
        # The service retains only a route reference. Recheck it at the
        # send boundary, including after a cooldown or disconnection.
        target = discord_connect.webhook_target(token, channel)
        if not target:
            return False, 403, None
        hook_id, secret = target
        if (not re.fullmatch(r"[1-9][0-9]{0,19}", str(hook_id))
                or not isinstance(secret, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]{3,256}", secret)):
            return False, 403, None
        key = f"hook:{hook_id}"
    else:
        # A bot notification may have been queued before the user switched
        # to connected channels. Never post to that obsolete destination.
        try:
            if discord_connect.snapshot()["configured"]:
                return False, 403, None
        except (VaultError, OSError, ValueError):
            return False, 403, None
        key = hashlib.sha256(str(token).encode()).hexdigest()
    context = (key, channel)
    worker = threading.current_thread()
    with _lock:
        denied = _denied.get(worker, {}).get(context)
        if denied:
            return False, denied, None
        left = max(rate.remaining(scope) for scope in _scopes(key, channel, "POST"))
    if left > 0:
        return False, 429, left
    if hook:
        url = f"{API}/webhooks/{hook_id}/{secret}"
        params = {"with_components": "true", "wait": "true"}
        kwargs = {"params": params, "timeout": timeout, "allow_redirects": False}
        payload = {"allowed_mentions": {"parse": []}, **payload}
    else:
        url = f"{API}/channels/{channel}/messages"
        kwargs = {"headers": {"Authorization": f"Bot {token}"}, "timeout": timeout}
    if files:
        for attachment in files.values():
            if len(attachment) > 1 and hasattr(attachment[1], "seek"):
                attachment[1].seek(0)
        kwargs.update(data={"payload_json": json.dumps(payload)}, files=files)
    else:
        kwargs["json"] = payload
    try:
        r = requests.post(url, **kwargs)
    except (requests.RequestException, ValueError):
        # Request exceptions can include a webhook URL with its secret.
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
        if r.status_code in (401, 403) or (hook and r.status_code == 404):
            _denied.setdefault(worker, {})[context] = r.status_code
    if h.get("cf-mitigated", "").lower() == "challenge":
        raise DeliveryUnknown("Discord request blocked by challenge; no automatic retry")
    if r.status_code == 429:
        # A gateway/unrecognized body is not proof of a safe message rejection.
        safe = isinstance(body, dict) and rate.number(body.get("retry_after")) is not None
        return False, 429, delay if safe and basis != "backoff" else None
    if r.status_code >= 500:
        raise DeliveryUnknown("Discord notification delivery unknown; no automatic retry")
    if receipt is not None and 200 <= r.status_code < 300:
        if (not isinstance(body, dict) or body.get("channel_id") != channel
                or not re.fullmatch(r"[1-9][0-9]{0,19}", str(body.get("id", "")))):
            raise DeliveryUnknown("Missing Discord message receipt")
        receipt["id"] = str(body["id"])
    return 200 <= r.status_code < 300, r.status_code, 0.0


def send_message(channel, hook_id, content, files):
    """Send through the selected connection and require Discord's message ID."""
    receipt = {}
    handle = discord_connect.PREFIX + "sender:" + hook_id
    ok, status, delay = _request(handle, channel, {"content": content}, files, 30,
                                 receipt=receipt)
    if (status == 429 and delay is None) or status == 408 or 300 <= status < 400:
        raise DeliveryUnknown("Discord did not confirm delivery")
    if not ok:
        raise Rejected(status)
    return receipt


def post(token, channel_id, payload, files=None, timeout=15):
    """Return (ok, status, retry_after); None means an unsafe retry hint."""
    return _request(token, channel_id, payload, files, timeout)
