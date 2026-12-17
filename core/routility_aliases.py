"""Anonymous, bounded-cache RoUtility item metadata for canonical items.

Only validated public-feed fields are kept: acronym aliases, boolean item
flags, and the explicit `bundleId` identity mapping. A row without a valid
`bundleId` stays keyed by its own id; a bundle row is keyed by the explicit
bundle id so catalog lookups can find it. Conflicting identities for one key
reject the whole payload instead of attaching one item's data to another.
"""
import json
import re
import threading
import time

from core import routility_public
from core.ad_valuation import amount

URL = routility_public.ITEMS
_ID = re.compile(r"[1-9][0-9]*\Z")
_DEMAND_LEVELS = ("terrible", "very low", "low", "normal", "high", "very high", "amazing", "rare", "demand rare", "low demand rare")
_lock = threading.Lock()
_cache = {"at": 0.0, "retry_at": 0.0, "items": {}, "loaded": False}


def _reset_for_tests():
    with _lock:
        _cache.update(at=0.0, retry_at=0.0, items={}, loaded=False)


def _badges(row):
    """Ordered, validated badge keys for one public-feed row."""
    keys = []
    for flag in ("projected", "hyped", "hoarded"):
        if row.get(flag) is True:
            keys.append(flag)
    if row.get("ultra") is True:
        keys.append("ultra-rare")
    elif row.get("rare") is True:
        keys.append("rare")
    return keys


def _parse(payload):
    items = {}
    for row in payload["items"]:
        if not isinstance(row, dict):
            continue
        source_id = str(row.get("id", ""))
        if not _ID.fullmatch(source_id):
            continue
        bundle = row.get("bundleId")
        item_id, is_bundle = source_id, False
        if bundle is not None:
            bundle = str(bundle)
            if not _ID.fullmatch(bundle):
                continue
            item_id, is_bundle = bundle, True
        identity = (source_id, bundle if is_bundle else None)
        previous = items.get(item_id)
        if previous and previous["identity"] != identity:
            raise ValueError("Routility item identity collision")
        entry = items.setdefault(item_id, {
            "identity": identity, "bundle": is_bundle, "aliases": [], "badges": []})
        assigned_value = amount(row.get("value"))
        rap = amount(row.get("rap"))
        value = assigned_value or rap
        usd = amount(row.get("usd"))
        raw_demand = row.get("demand")
        demand = " ".join(raw_demand.casefold().split()) if isinstance(raw_demand, str) else None
        entry["prices"] = {"routility_value": float(value) if value else None,
                           "routility_usd": float(usd) if usd else None,
                           "routility_uses_rap": not assigned_value and bool(rap),
                           "demand": demand if demand in _DEMAND_LEVELS else None}
        acronym = row.get("acr")
        if isinstance(acronym, str) and acronym.strip():
            acronym = acronym.strip().casefold()
            if acronym not in entry["aliases"]:
                entry["aliases"].append(acronym)
        for badge in _badges(row):
            if badge not in entry["badges"]:
                entry["badges"].append(badge)
    return items


def _copy(items):
    return {key: {"aliases": list(value["aliases"]), "badges": list(value["badges"]),
                  "bundle": bool(value["bundle"])}
            for key, value in items.items()}


def get_items(fetcher=None, now=None):
    """Canonical id -> {aliases, badges, bundle} from the anonymous feed."""
    clock = time.monotonic if now is None else lambda: now
    with _lock:
        start = clock()
        if (_cache["loaded"] and start - _cache["at"] < 60) or start < _cache["retry_at"]:
            return _copy(_cache["items"]) if start - _cache["at"] <= 300 else {}
        try:
            response = routility_public.get(fetcher=fetcher)
            if response.status_code != 200:
                raise ValueError("unexpected Routility response")
            payload = json.loads(response.text)
            if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
                raise ValueError("invalid Routility catalog")
            items = _parse(payload)
            _cache.update(at=clock(), retry_at=0.0, items=items, loaded=True)
        except routility_public.CoolingDown:
            # Keep the shared deadline. A read just before it expires must
            # not silently extend the cooldown.
            pass
        except Exception:
            _cache["retry_at"] = clock() + 30
        # A slow failed request can cross the five-minute stale boundary.
        return _copy(_cache["items"]) if clock() - _cache["at"] <= 300 else {}


def get_aliases(fetcher=None, now=None):
    return {key: value["aliases"] for key, value in get_items(fetcher, now).items()}


def get_badges(fetcher=None, now=None):
    return {key: value["badges"] for key, value in get_items(fetcher, now).items()}


def bundle_alias_ids(fetcher=None, now=None):
    """Keys that came from an explicit `bundleId`, not from a bundle's own id."""
    return {key for key, value in get_items(fetcher, now).items() if value["bundle"]}


def trade_bundle_ids():
    """Map canonical bundle IDs to RoUtility's public item IDs."""
    items = get_items()
    with _lock:
        return {key: row["identity"][0] for key, row in _cache["items"].items()
                if key in items and row["bundle"]}


def get_prices():
    """Read canonical prices from the shared public-items cache."""
    items = get_items()
    with _lock:
        return {key: dict(row["prices"]) for key, row in _cache["items"].items() if key in items}
