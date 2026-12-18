"""Shared Rolimons/Roblox API helpers: item-name cache, tags, ad posting, JWT."""
import base64
import json
import re
import time

import requests

from core import state

# numeric ids are internal identity keys only; the createad API takes
# request.tags as strings with these names:
# any, demand, rares, robux, upgrade, downgrade, rap,
# wishlist, projecteds, adds
TAG_MAP = {
    "upgrade": 0, "downgrade": 1, "any": 2, "demand": 3, "rap": 4,
    "wishlist": 5, "robux": 6, "adds": 7, "projecteds": 8, "projected": 8,
    "rare items": 9, "rares": 9,
}
TAG_NAMES = {
    0: "upgrade", 1: "downgrade", 2: "any", 3: "demand", 4: "rap",
    5: "wishlist", 6: "robux", 7: "adds", 8: "projecteds", 9: "rares",
}

_NAMES_CACHE_PATH = ("item caches", "item_names_cache.json")
_NAMES_CACHE = {}
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36")
TRADE_AD_CREATE_URL = "https://api.rolimons.com/tradeads/v2/createad"


class UnmappedTradeAdBundle(RuntimeError):
    def __init__(self, bundle_id):
        self.bundle_id = str(bundle_id)
        super().__init__(self.bundle_id)


def trade_ad_payload_ids(trade, bundle_ids, item_map):
    """Translate canonical bundle IDs for RoUtility only, preserving saved ads."""
    bundles = {str(item_id) for item_id in bundle_ids}
    result = dict(trade)
    for key in ("offering", "asking_ids"):
        converted = []
        for item_id in trade.get(key, []):
            text = str(item_id)
            if text not in bundles:
                converted.append(item_id)
                continue
            legacy = item_map.get(text)
            if not legacy:
                raise UnmappedTradeAdBundle(text)
            converted.append(int(legacy))
        result[key] = converted
    return result


def _cache_path():
    return state.store_path(*_NAMES_CACHE_PATH)


def load_item_names_cache():
    global _NAMES_CACHE
    try:
        with open(_cache_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        _NAMES_CACHE = data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        _NAMES_CACHE = {}
    return _NAMES_CACHE


def save_item_names_cache():
    try:
        with open(_cache_path(), "w", encoding="utf-8") as f:
            json.dump(_NAMES_CACHE, f, indent=2)
    except OSError:
        pass


def get_item_name(asset_id):
    if str(asset_id) == "__RANDOM__":
        return "Random Item"
    return _NAMES_CACHE.get(str(asset_id), str(asset_id))


def fetch_item_names(asset_ids, log=print):
    """Fill the cache for uncached ids (batch 120, catalog API). Returns
    (ok_count, failed_count)."""
    missing = [i for i in set(asset_ids) if str(i) not in _NAMES_CACHE]
    if not missing:
        return 0, 0
    session = requests.Session()
    session.headers.update({"User-Agent": _UA, "Accept": "application/json",
                            "Content-Type": "application/json"})
    ok = failed = 0
    url = "https://catalog.roblox.com/v1/catalog/items/details"
    for i in range(0, len(missing), 120):
        chunk = missing[i:i + 120]
        # a hand-edited trade loop can hold non-numeric ids: count them as
        # failed instead of letting int() kill the caller's thread
        good = [a for a in chunk if str(a).isdigit()]
        failed += len(chunk) - len(good)
        if not good:
            continue
        payload = {"items": [{"itemType": "Asset", "id": int(a)} for a in good]}
        try:
            r = session.post(url, json=payload, timeout=10)
            if r.status_code == 403 and "x-csrf-token" in r.headers:
                session.headers.update({"X-CSRF-TOKEN": r.headers["x-csrf-token"]})
                r = session.post(url, json=payload, timeout=10)
            if r.status_code == 200:
                for item in r.json().get("data", []):
                    # a null name row must not poison the cache: _describe does
                    # ", ".join(...) on these and None would TypeError the post
                    _NAMES_CACHE[str(item.get("id"))] = (
                        item.get("name") or str(item.get("id")))
                    ok += 1
            else:
                failed += len(chunk)
                log(f"name fetch batch failed: HTTP {r.status_code}")
        except Exception as e:
            failed += len(chunk)
            log(f"name fetch error: {e}")
        time.sleep(1)  # gentle between batches
    save_item_names_cache()
    return ok, failed


def parse_tags(tag_string):
    """Comma-separated tag names -> numeric tag values."""
    if not tag_string or not isinstance(tag_string, str):
        return []
    return [TAG_MAP[t] for t in (x.strip().lower() for x in tag_string.split(","))
            if t in TAG_MAP]


def tag_names(tag_ids):
    return [TAG_NAMES[t].title() for t in tag_ids if t in TAG_NAMES]


def roli_verification_expiry(token):
    """Return JWT exp as epoch seconds, or None if unparseable."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload)).get("exp")
    except Exception:
        return None


def _trade_id(value):
    if not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)) or int(value) > 2**63 - 1:
        raise ValueError("invalid trade ID")
    return int(value)


def trade_ad_payload(trade, player_id, bundle_ids):
    """Serialize one resolved loop entry without changing its order or copies."""
    bundles = set(map(str, bundle_ids))

    def items(ids):
        if not isinstance(ids, list):
            raise ValueError("invalid item list")
        return [{"item_id": _trade_id(i), "item_type": 2 if str(i) in bundles else 1}
                for i in ids]

    robux = trade.get("offer_robux", 0)
    tags = trade["asking_tags"]
    if type(robux) is not int or robux < 0:
        raise ValueError("invalid Robux amount")
    if not isinstance(tags, list) or any(type(t) is not int or t not in TAG_NAMES for t in tags):
        raise ValueError("invalid request tags")
    offer = {"items": items(trade["offering"])}
    requested = items(trade["asking_ids"])
    if not 1 <= len(offer["items"]) <= 4 or not 1 <= len(requested) + len(tags) <= 4:
        raise ValueError("invalid number of trade slots")
    if robux:
        offer["robux"] = robux
    return {"player_id": _trade_id(player_id), "offer": offer,
            "request": {"items": requested,
                        "tags": [TAG_NAMES[t] for t in tags]}}


def trade_ad_session():
    """Use a fresh session per request, without system credentials or proxy settings."""
    from core import updates
    session = requests.Session()
    session.trust_env = False
    session.headers.update({
        "Accept": "application/json",
        "User-Agent": f"Limdex-Market/{updates.VERSION} (+https://github.com/qinaustin-star/{updates.REPOSITORY})",
    })
    return session


def post_trade_ad(trade, player_id, roli_verification, bundle_ids):
    """Send one v2 ad. Do not retry or forward the verification cookie."""
    try:
        payload = trade_ad_payload(trade, player_id, bundle_ids)
    except (KeyError, TypeError, ValueError):
        return False, "Invalid trade ad"
    if not isinstance(roli_verification, str) or not re.fullmatch(r"[!-:<-~]+", roli_verification):
        return False, "Invalid Rolimons verification cookie"
    headers = {"Cookie": f"_RoliVerification={roli_verification}"}
    try:
        with trade_ad_session() as session:
            r = session.post(TRADE_AD_CREATE_URL, json=payload, headers=headers,
                             timeout=15, allow_redirects=False)
        if r.status_code in (200, 201):
            result = r.json()
            if isinstance(result, dict) and result.get("success") is True:
                return True, "posted"
            return False, "Rolimons did not confirm the ad"
        if r.status_code == 403:
            body_head = r.text[:4000].lower()
            if "cloudflare" in body_head or "<html" in body_head:
                return False, "Cloudflare blocked the POST (HTTP 403)"
        return False, f"HTTP {r.status_code}"
    except Exception as exc:
        # Response bodies and exception messages can include request secrets.
        return False, f"Rolimons POST failed ({type(exc).__name__})"
