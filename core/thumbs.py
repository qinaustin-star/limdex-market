"""Item thumbnails: persistent disk cache + batch-50 fetch-missing-only.

Thumbnails must be fetched server-side (the API sends no CORS headers).
Cache file mirrors the Unified App convention: {str(asset_id): image_url}.

Roblox thumbnail URLs expire: they embed their lifetime in the path
(tr.rbxcdn.com/180DAY-<hash>/...), so a link is dead after 180 days and
returns 403. A plain {id: url} cache therefore rots permanently - the id is
"cached", so it is never refetched, and the image is gone for good. Each entry
now records when it was fetched and anything past TTL_DAYS is refetched.
Legacy string entries carry no timestamp and are treated as expired, so an
existing cache heals itself on the first run.

Failed/missing ids stay absent so they retry on the next call.
"""
import json
import os
import time

import requests

from core import state

THUMB_URL = "https://thumbnails.roblox.com/v1/assets"
BUNDLE_URL = "https://thumbnails.roblox.com/v1/bundles/thumbnails"
# bundles aren't assets: the /assets endpoint returns nothing for them and
# the /batch endpoint rejects BundleThumbnail requests (verified: 400 code 4)
# - bundles have their own dedicated thumbnails endpoint
CACHE_FILE = os.path.join("item caches", "item_images_cache.json")
# oldest entries are dropped past this: months of browsing must not grow the
# file (rewritten in full on every save) without bound
CACHE_MAX = 5000
# Roblox signs URLs for 180 days; refresh with margin so an image never goes
# stale while the page is open.
TTL_DAYS = 170
TTL_SECONDS = TTL_DAYS * 86400
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/145.0.0.0 Safari/537.36")


_cache_memo = [None, 0.0, None]  # [path, mtime_ns, dict] - the up-to-5000-
# entry file was re-parsed on every call; now it only re-reads when the
# file actually changed.


def load_cache():
    p = state.store_path(CACHE_FILE)
    try:
        mt = os.stat(p).st_mtime_ns
    except OSError:
        return {}
    if _cache_memo[0] == p and _cache_memo[1] == mt:
        return dict(_cache_memo[2])
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    data = data if isinstance(data, dict) else {}
    _cache_memo[0], _cache_memo[1], _cache_memo[2] = p, mt, data
    return dict(data)


def _entry_url(value):
    """Cached value -> url string. Accepts the current {url, at} dict and the
    legacy bare-string form so old cache files keep working."""
    if isinstance(value, dict):
        return value.get("url") or ""
    return value or ""


def _entry_at(value):
    """Cached value -> fetch timestamp; legacy string entries count as 0."""
    if isinstance(value, dict):
        try:
            return int(value.get("at") or 0)
        except (TypeError, ValueError):
            return 0
    return 0


def _is_fresh(value, now=None):
    """False for anything past TTL, and for legacy entries with no timestamp."""
    at = _entry_at(value)
    if at <= 0:
        return False
    return ((now or time.time()) - at) < TTL_SECONDS


def save_cache(cache):
    try:
        # Evict least-recently-fetched first. Plain insertion order would let a
        # cache full of expired urls push out fresh ones.
        while len(cache) > CACHE_MAX:
            oldest = min(cache, key=lambda k: _entry_at(cache[k]))
            cache.pop(oldest, None)
        tmp = state.store_path(CACHE_FILE) + f".{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2)
        os.replace(tmp, state.store_path(CACHE_FILE))
    except OSError:
        pass


def _parse_thumbs(payload):
    out = {}
    for row in (payload or {}).get("data", []) or []:
        if row.get("state") != "Completed" or not row.get("imageUrl"):
            continue
        out[str(row.get("targetId"))] = row["imageUrl"]
    return out


def fetch_thumbnails(asset_ids, fetcher=None, bundle_ids=()):
    """{str(asset_id): image_url} for ids, fetching only what the cache cannot
    supply - cache misses *and* entries past TTL, since an expired Roblox url
    403s and is otherwise never retried. Ids in bundle_ids are fetched as
    BundleThumbnail via the batch endpoint (the /assets endpoint ignores them).
    Returns the merged map as plain url strings (cache is updated on disk)."""
    cache = load_cache()
    bundles = {str(b) for b in bundle_ids or ()}
    now = time.time()
    missing, seen = [], set()
    for asset_id in asset_ids or []:
        key = str(asset_id)
        if key in seen:
            continue
        seen.add(key)
        if key in cache and _is_fresh(cache[key], now):
            continue
        missing.append(key)
    if missing:
        get = fetcher or requests.get
        headers = {"User-Agent": BROWSER_UA,
                   "Content-Type": "application/json"}
        fetched = {}
        asset_missing = [k for k in missing if k not in bundles]
        bundle_missing = [k for k in missing if k in bundles]
        for i in range(0, len(asset_missing), 50):
            batch = asset_missing[i:i + 50]
            params = [("assetIds", a) for a in batch] + [
                ("format", "Png"), ("isCircular", "false"), ("size", "420x420")]
            try:
                response = get(THUMB_URL, params=params, headers=headers,
                               timeout=15)
                if response.status_code == 200:
                    fetched.update(_parse_thumbs(response.json()))
            except Exception:
                continue
        for i in range(0, len(bundle_missing), 50):
            batch = bundle_missing[i:i + 50]
            params = [("bundleIds", b) for b in batch] + [
                ("format", "Png"), ("size", "420x420")]
            try:
                response = get(BUNDLE_URL, params=params, headers=headers,
                               timeout=15)
                if response.status_code == 200:
                    fetched.update(_parse_thumbs(response.json()))
            except Exception:
                continue
        if fetched:
            for key, url in fetched.items():
                cache[key] = {"url": url, "at": int(now)}
            save_cache(cache)
    # Callers want plain urls, not the stored entry shape.
    return {key: _entry_url(value) for key, value in cache.items()}
