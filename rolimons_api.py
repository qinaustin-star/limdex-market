"""Shared Rolimons/Roblox API helpers: item-name cache, tags, ad posting, JWT."""
import base64
import json
import re
import threading
import time

import requests

from core import state

# numeric ids are internal identity keys only; the createad API takes
# request_tags as STRINGS (ground truth: tradeadcatalog4.js) with exactly
# these names: any, demand, rares, robux, upgrade, downgrade, rap,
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
TRADE_AD_CREATE_URL = "https://www.rolimons.com/tradeadcreate"
_TRADE_AD_MAP_LOCK = threading.Lock()
_TRADE_AD_MAP_CACHE = {"at": 0.0, "data": None, "error": None}


class TradeAdMapError(RuntimeError):
    pass


class UnmappedTradeAdBundle(TradeAdMapError):
    def __init__(self, bundle_id):
        self.bundle_id = str(bundle_id)
        super().__init__(self.bundle_id)


def _reset_trade_ad_item_map():
    with _TRADE_AD_MAP_LOCK:
        _TRADE_AD_MAP_CACHE.update(at=0.0, data=None, error=None)


def parse_trade_ad_item_map(html):
    """Parse Rolimons' own bundle-ID -> legacy asset-ID trade-ad mapping."""
    match = re.search(r"\bvar\s+item_details\s*=\s*", html or "")
    if not match:
        raise TradeAdMapError("trade-ad item map missing")
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise TradeAdMapError("duplicate trade-ad item key")
            result[key] = value
        return result
    try:
        rows, _ = json.JSONDecoder(object_pairs_hook=unique_object).raw_decode(
            html, match.end())
    except (TypeError, ValueError) as exc:
        raise TradeAdMapError("trade-ad item map malformed") from exc
    if not isinstance(rows, dict):
        raise TradeAdMapError("trade-ad item map malformed")

    result = {}
    for key, row in rows.items():
        if not isinstance(key, str) or not key.startswith("2:"):
            continue
        bundle_id = key[2:]
        if not re.fullmatch(r"[1-9][0-9]*", bundle_id):
            continue
        if (not isinstance(row, list) or len(row) < 12 or type(row[9]) is not int
                or row[9] != 2 or str(row[10]) != bundle_id
                or isinstance(row[10], bool) or type(row[11]) is not int
                or row[11] <= 0):
            continue
        legacy_id = str(row[11])
        previous = result.get(bundle_id)
        if previous is not None and previous != legacy_id:
            raise TradeAdMapError("conflicting bundle mapping")
        result[bundle_id] = legacy_id
    return result


def trade_ad_item_map(fetcher=None, now=None):
    """Cached public mapping; a failed fetch raises and is retried after 30s."""
    now = time.time() if now is None else now
    with _TRADE_AD_MAP_LOCK:
        cache = _TRADE_AD_MAP_CACHE
        ttl = 30 if cache["error"] else 1800
        if cache["at"] and now - cache["at"] < ttl:
            if cache["error"]:
                raise TradeAdMapError(cache["error"])
            return dict(cache["data"] or {})
        try:
            if fetcher is None:
                from curl_cffi import requests as cffi_requests
                fetcher = cffi_requests.get
            response = fetcher(TRADE_AD_CREATE_URL, timeout=20,
                               allow_redirects=False, impersonate="chrome")
            if (response.status_code != 200 or
                    response.url != TRADE_AD_CREATE_URL):
                raise TradeAdMapError(
                    f"trade-ad item map HTTP {response.status_code}")
            data = parse_trade_ad_item_map(response.text)
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            cache.update(at=now, data=None, error=message)
            raise TradeAdMapError(message) from exc
        cache.update(at=now, data=data, error=None)
        return dict(data)


def trade_ad_payload_ids(trade, bundle_ids, item_map):
    """Return a posting-only copy with canonical bundle IDs translated."""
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


def post_trade_ad(trade, player_id, roli_verification):
    """POST a trade ad via curl_cffi (Chrome TLS). Returns (ok:bool, msg:str).

    trade: {name, offering[int ids], offer_robux, asking_ids, asking_tags}
    """
    from curl_cffi import requests as cffi_requests
    payload = {
        "player_id": player_id,
        "offer_item_ids": trade["offering"],
        "request_item_ids": trade["asking_ids"],
        "request_tags": [TAG_NAMES.get(t) for t in trade["asking_tags"]
                         if t in TAG_NAMES],
    }
    if trade.get("offer_robux", 0) > 0:
        payload["offer_robux"] = trade["offer_robux"]
    headers = {"Cookie": f"_RoliVerification={roli_verification}"}
    try:
        r = cffi_requests.post(
            "https://api.rolimons.com/tradeads/v1/createad", json=payload,
            headers=headers, impersonate="chrome", timeout=15)
        try:
            rj = r.json()
        except ValueError:
            rj = {}
        if r.status_code in (200, 201) and rj.get("success", False):
            return True, "posted"
        body_head = r.text[:4000].lower()
        if r.status_code == 403 and ("cloudflare" in body_head or "<html" in body_head):
            return False, ("Cloudflare blocked the POST (fingerprint/IP level, "
                           f"ray: {r.headers.get('cf-ray', 'n/a')})")
        return False, f"HTTP {r.status_code}: {r.text[:200]}"
    except Exception as e:
        return False, f"error: {e}"
