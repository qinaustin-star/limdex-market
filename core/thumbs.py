"""Item thumbnails: persistent disk cache + batch-50 fetch-missing-only.

Thumbnails must be fetched server-side (the API sends no CORS headers).
Cache file mirrors the Unified App convention: {str(asset_id): image_url}.
Failed/missing ids stay absent so they retry on the next call.
"""
import json
import os

import requests

from core import state

THUMB_URL = "https://thumbnails.roblox.com/v1/assets"
BATCH_URL = "https://thumbnails.roblox.com/v1/batch"
# bundles aren't assets: the /assets endpoint returns nothing for them, so
# bundle icons go through the batch endpoint with type BundleThumbnail
BUNDLE_TYPE = "BundleThumbnail"
CACHE_FILE = os.path.join("item caches", "item_images_cache.json")
# oldest entries are dropped past this: months of browsing must not grow the
# file (rewritten in full on every save) without bound
CACHE_MAX = 5000
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/145.0.0.0 Safari/537.36")


def load_cache():
    try:
        with open(state.store_path(CACHE_FILE), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cache(cache):
    try:
        while len(cache) > CACHE_MAX:
            cache.pop(next(iter(cache)))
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
    """{str(asset_id): image_url} for ids, fetching only cache misses in
    batches of 50. Ids in bundle_ids are fetched as BundleThumbnail via the
    batch endpoint (the /assets endpoint ignores them). Returns the merged
    map (cache is updated on disk)."""
    cache = load_cache()
    bundles = {str(b) for b in bundle_ids or ()}
    missing, seen = [], set()
    for asset_id in asset_ids or []:
        key = str(asset_id)
        if key in seen or key in cache:
            continue
        seen.add(key)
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
            body = {"requests": [{"type": BUNDLE_TYPE, "targetId": int(b),
                                  "format": "Png", "size": "420x420"}
                                 for b in batch]}
            try:
                response = get(BATCH_URL, json=body, headers=headers,
                               timeout=15)
                if response.status_code == 200:
                    fetched.update(_parse_thumbs(response.json()))
            except Exception:
                continue
        if fetched:
            cache.update(fetched)
            save_cache(cache)
    return cache
