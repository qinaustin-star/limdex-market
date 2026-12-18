"""Rolimons catalog: itemdetails v3 fetch (30-min cache), name search, list migration.

The full catalog (assets + bundles, thousands of entries) backs the wanted
list search. One-time migration converts legacy inventory_txt/wanted_txt
name lines into inventory_ids/wanted_ids via the normalized-name index.
"""
from functools import lru_cache
from itertools import chain, islice
import time

import requests

ITEMDETAILS_URL = "https://api.rolimons.com/items/v3/itemdetails"
CATALOG_TTL = 1800

_CACHE = {"at": 0.0, "data": None, "bundles": None}


class ItemCatalog(dict):
    """Keep item types tied to the prices from the same API response."""
    def __init__(self, assets, bundles):
        super().__init__(assets)
        self.collisions = frozenset(self.keys() & bundles.keys())
        self.update(bundles)
        self.bundles = frozenset(bundles)


def catalog_bundles(details):
    if isinstance(details, ItemCatalog):
        return details.bundles
    return _CACHE.get("bundles") or set()


def fetch_itemdetails(fetcher=None):
    """Raw itemdetails v3 payload (assets + bundles merged into one dict)."""
    get = fetcher or requests.get
    response = get(ITEMDETAILS_URL, timeout=15)
    response.raise_for_status()
    data = response.json()
    bundles = data.get("bundles", {})
    assets = data.get("assets", {})
    if (data.get("success") is False or not isinstance(bundles, dict)
            or not isinstance(assets, dict) or not (assets or bundles)):
        raise ValueError("invalid item catalog")
    return ItemCatalog(assets, bundles)


def get_catalog(fetcher=None, now=None):
    """Catalog dict, refreshed at most every CATALOG_TTL seconds."""
    at = (now or time.time)()
    if _CACHE["data"] is None or at - _CACHE["at"] >= CATALOG_TTL:
        details = fetch_itemdetails(fetcher)
        _CACHE.update(data=details, bundles=details.bundles, at=at)
    return _CACHE["data"]


def bundle_ids(fetcher=None, now=None):
    """Set of bundle id strings from the catalog cache (refreshes with the
    same TTL as get_catalog). Roblox serves bundle icons from a different
    thumbnails endpoint, so callers need the split."""
    return catalog_bundles(get_catalog(fetcher, now))


def build_name_index(itemdetails):
    """Normalized item name -> id string (first id wins on collisions)."""
    from services.trade_alerter import normalize_item_name
    index = {}
    for item_id, details in (itemdetails or {}).items():
        if not isinstance(details, list) or not details or not details[0]:
            continue
        name = normalize_item_name(details[0])
        if name and name not in index:
            index[name] = str(item_id)
    return index


def _rare_flag(details):
    """API v3 index 8 (Rare): 1 means rare. -1/0/missing means not."""
    try:
        return details[8] == 1
    except (IndexError, TypeError):
        return False


def merge_badges(rare, projected, routility_badges=None):
    """Ordered badge keys; Ultra-rare supersedes Rare, as in Trade Bot."""
    rt = {str(key).casefold() for key in (routility_badges or ()) if isinstance(key, str)}
    keys = []
    if projected or "projected" in rt:
        keys.append("projected")
    if "hyped" in rt:
        keys.append("hyped")
    if "hoarded" in rt:
        keys.append("hoarded")
    if "ultra-rare" in rt:
        keys.append("ultra-rare")
    elif rare or "rare" in rt:
        keys.append("rare")
    return keys


class CatalogLookup:
    """Resolve cards against one catalog and provider snapshot per request."""

    def __init__(self, catalog, *, routility_aliases=None, bundle_ids=(),
                 routility_badges=None, explicit_bundle_ids=()):
        self.catalog = catalog or {}
        self._aliases = routility_aliases or {}
        self._badges = routility_badges or {}
        # An asset and a bundle may share an id. Exclude asset-only aliases
        # for those collisions, computing this set once per batch.
        self._unmapped = set(map(str, bundle_ids))
        self._unmapped.difference_update(map(str, explicit_bundle_ids))

    def aliases(self, item_id):
        values = self._aliases.get(item_id)
        if not values or item_id in self._unmapped:
            return []
        return list(dict.fromkeys(
            value.strip().casefold()
            for value in values if isinstance(value, str) and value.strip()))

    def fields(self, item_id, details, aliases, *, fallback=""):
        rap = details[2] if isinstance(details[2], (int, float)) else 0
        value = details[3] if isinstance(details[3], (int, float)) else 0
        rare = _rare_flag(details)
        projected = len(details) > 7 and details[7] == 1
        return {"name": details[0] or fallback, "acronym": details[1] or "",
                "search_aliases": aliases, "value": value or 0, "rap": rap or 0,
                "rare": rare, "badges": merge_badges(rare, projected, self._badges.get(item_id)),
                "demand": details[5] if len(details) > 5 else None,
                "trend": details[6] if len(details) > 6 else None,
                "projected": projected}

    def get(self, item_id):
        key = str(item_id)
        details = self.catalog.get(key)
        if not isinstance(details, list) or len(details) < 4:
            return None
        return self.fields(key, details, self.aliases(key), fallback=f"ID:{key}")


@lru_cache(maxsize=8192)
def _normalized_catalog_name(name):
    # Cache public names only. A rename gets a new key, and all prices,
    # aliases and badges are still read from the current request.
    from services.trade_alerter import normalize_item_name
    return normalize_item_name(name)


def search_catalog(query, catalog, limit=100, offset=0, *, routility_aliases=None,
                   bundle_ids=(), routility_badges=None, explicit_bundle_ids=()):
    """Page valid rows, ranking id, exact acronym/alias, prefix, then name.

    Preserve catalog order within each rank. Blank queries browse all valid
    rows in catalog order.
    """
    from services.trade_alerter import normalize_item_name
    offset = max(0, offset)
    if limit <= 0 or offset >= len(catalog or {}):
        return []
    lookup = CatalogLookup(catalog, routility_aliases=routility_aliases, bundle_ids=bundle_ids,
                           routility_badges=routility_badges, explicit_bundle_ids=explicit_bundle_ids)
    valid = ((str(key), details) for key, details in catalog.items()
             if isinstance(details, list) and len(details) >= 4)
    stop = min(offset + limit, len(catalog))
    raw = (query or "").strip().lower()
    if not raw:
        # Skip off-page entries before building their aliases and display fields.
        return [{"id": key, **lookup.fields(key, details, lookup.aliases(key))}
                for key, details in islice(valid, offset, stop)]

    # Keep raw ids and digit-led acronyms. Normalizing "8mr" leaves "r",
    # which must not trigger one-letter acronym prefix matches.
    needle = normalize_item_name(query)
    tokens = (raw, needle) if len(needle) >= 2 and raw != needle else (raw,)
    prefixes = tuple(token for token in tokens if len(token) >= 2)
    ranked = [[], [], [], []]
    for key, details in valid:
        aliases = lookup.aliases(key)
        acronym = str(details[1] or "").strip().lower()
        if raw == key:
            rank = 0
        elif acronym in tokens or (aliases and any(a in tokens for a in aliases)):
            rank = 1
        elif prefixes and (acronym.startswith(prefixes)
                           or (aliases and any(a.startswith(prefixes) for a in aliases))):
            rank = 2
        else:
            name = _normalized_catalog_name(details[0] or "")
            if not ((needle and needle in name) or raw in name):
                continue
            rank = 3
        # Later rows can outrank existing matches, but cannot displace an
        # earlier match of the same rank. Defer card formatting until paging.
        if len(ranked[rank]) < stop:
            ranked[rank].append((key, details, aliases))
    page = islice(chain.from_iterable(ranked), offset, stop)
    return [{"id": key, **lookup.fields(key, details, aliases)}
            for key, details, aliases in page]


def catalog_entry(item_id, catalog, *, routility_aliases=None, bundle_ids=(),
                  routility_badges=None, explicit_bundle_ids=()):
    """Single row, or None when unknown. Use CatalogLookup for batches."""
    return CatalogLookup(catalog, routility_aliases=routility_aliases, bundle_ids=bundle_ids,
                         routility_badges=routility_badges,
                         explicit_bundle_ids=explicit_bundle_ids).get(item_id)


def migrate_lists(cfg, index):
    """One-time txt -> id migration. Returns {key: (matched, unmatched)}.

    Only migrates a list whose id key is still empty; clears the txt key
    (matched or not) so this never runs twice.
    """
    from services.trade_alerter import normalize_item_name
    result = {}
    section = (cfg or {}).get("trade_alerts", {})
    for txt_key, id_key in (("inventory_txt", "inventory_ids"),
                            ("wanted_txt", "wanted_ids")):
        text = section.get(txt_key) or ""
        if section.get(id_key) or not text.strip():
            if not text.strip():
                section[txt_key] = ""
            continue
        matched, unmatched = [], 0
        for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            name = line.strip()
            if not name or name.startswith("#"):
                continue
            item_id = (index or {}).get(normalize_item_name(name))
            if item_id and item_id not in matched:
                matched.append(item_id)
            else:
                unmatched += 1
        section[id_key] = matched
        section[txt_key] = ""
        result[id_key] = (len(matched), unmatched)
    return result
