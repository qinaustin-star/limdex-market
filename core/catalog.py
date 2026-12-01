"""Rolimons catalog: itemdetails v3 fetch (30-min cache), name search, list migration.

The full catalog (assets + bundles, thousands of entries) backs the wanted
list search. One-time migration converts legacy inventory_txt/wanted_txt
name lines into inventory_ids/wanted_ids via the normalized-name index.
"""
import time

import requests

ITEMDETAILS_URL = "https://api.rolimons.com/items/v3/itemdetails"
CATALOG_TTL = 1800

_CACHE = {"at": 0.0, "data": None, "bundles": None}


def fetch_itemdetails(fetcher=None):
    """Raw itemdetails v3 payload (assets + bundles merged into one dict)."""
    get = fetcher or requests.get
    response = get(ITEMDETAILS_URL, timeout=15)
    response.raise_for_status()
    data = response.json()
    bundles = data.get("bundles", {})
    _CACHE["bundles"] = {str(k) for k in bundles} if isinstance(bundles, dict) else set()
    return {**data.get("assets", {}), **bundles}


def get_catalog(fetcher=None, now=None):
    """Catalog dict, refreshed at most every CATALOG_TTL seconds."""
    at = (now or time.time)()
    if _CACHE["data"] is None or at - _CACHE["at"] >= CATALOG_TTL:
        _CACHE["data"] = fetch_itemdetails(fetcher)
        _CACHE["at"] = at
    return _CACHE["data"]


def bundle_ids(fetcher=None, now=None):
    """Set of bundle id strings from the catalog cache (refreshes with the
    same TTL as get_catalog). Roblox serves bundle icons from a different
    thumbnails endpoint, so callers need the split."""
    get_catalog(fetcher, now)
    return _CACHE["bundles"] or set()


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


def _search_aliases(item_id, routility_aliases, bundles, explicit_bundles):
    """Aliases apply to assets and only to bundles with an explicit bundleId."""
    item_id = str(item_id)
    if item_id in bundles and item_id not in explicit_bundles:
        return []
    return list(dict.fromkeys(
        value.strip().casefold()
        for value in (routility_aliases or {}).get(item_id, [])
        if isinstance(value, str) and value.strip()))


def search_catalog(query, catalog, limit=100, offset=0, *, routility_aliases=None,
                   bundle_ids=(), routility_badges=None, explicit_bundle_ids=()):
    """Name-substring or acronym search over the catalog; capped at limit.

    Empty query returns valid rows in catalog order (browse mode), which
    combined with offset pages through the whole catalog.
    Acronym matches when the query equals or extends the acronym
    (case-insensitive), so "cdt"/"tj"/"emp" hit without "e" matching
    half the catalog. Acronym hits rank before name/id hits.

    Returns [{id, name, value, rap, rare, badges}] in catalog order.
    """
    from services.trade_alerter import normalize_item_name
    needle = normalize_item_name(query)
    # Acronym/id matching must use the raw query too: normalize_item_name
    # strips digit groups (pasted prices), so "8brc" -> "brc" and pure-id
    # queries -> "". Digit-led acronyms (8BRC, 8MR) were unfindable.
    raw = (query or "").strip().lower()
    ranked = [[], [], [], []]
    bundles = {str(item_id) for item_id in bundle_ids}
    explicit_bundles = {str(item_id) for item_id in explicit_bundle_ids}
    routility_aliases = routility_aliases or {}
    for item_id, details in (catalog or {}).items():
        if not isinstance(details, list) or len(details) < 4:
            continue
        name = details[0] or ""
        aliases = _search_aliases(item_id, routility_aliases, bundles, explicit_bundles)
        rank = 3
        if needle or raw:
            nname = normalize_item_name(name)
            acronym = str(details[1] or "").strip().lower()
            # acronym/id checks use the raw query: needle can be mangled to a
            # single char ("8mr" -> "r"), which prefix-floods every acronym.
            # needle still counts when >= 2 chars for inputs like "(cdt)".
            tokens = [raw, *([needle] if len(needle) >= 2 else [])]
            candidates = [acronym, *aliases]
            exact = any(candidate and candidate in tokens for candidate in candidates)
            acr_hit = exact or any(
                candidate and any(len(t) >= 2 and candidate.startswith(t) for t in tokens if t)
                for candidate in candidates)
            name_hit = ((needle and needle in nname) or (raw and raw in nname)
                        or raw == str(item_id))
            if not (acr_hit or name_hit):
                continue
            rank = 0 if raw == str(item_id) else 1 if exact else 2 if acr_hit else 3
        rap = details[2] if isinstance(details[2], (int, float)) else 0
        value = details[3] if isinstance(details[3], (int, float)) else 0
        rare = _rare_flag(details)
        projected = len(details) > 7 and details[7] == 1
        row = {"id": str(item_id), "name": name, "acronym": details[1] or "", "search_aliases": aliases,
               "value": value or 0, "rap": rap or 0,
               "rare": rare,
               "badges": merge_badges(rare, projected,
                                      (routility_badges or {}).get(str(item_id))),
               "demand": details[5] if len(details) > 5 else None,
               "trend": details[6] if len(details) > 6 else None,
               "projected": projected}
        ranked[rank].append(row)
        if not (needle or raw) and len(ranked[3]) >= offset + limit:
            break
    merged = [row for group in ranked for row in group]
    return merged[offset:offset + limit]


def catalog_entry(item_id, catalog, *, routility_aliases=None, bundle_ids=(),
                  routility_badges=None, explicit_bundle_ids=()):
    """Single catalog row -> {name, value, rap, rare, badges}, or None when unknown."""
    details = (catalog or {}).get(str(item_id))
    if not isinstance(details, list) or len(details) < 4:
        return None
    rap = details[2] if isinstance(details[2], (int, float)) else 0
    value = details[3] if isinstance(details[3], (int, float)) else 0
    bundles = {str(i) for i in bundle_ids}
    explicit_bundles = {str(i) for i in explicit_bundle_ids}
    aliases = _search_aliases(item_id, routility_aliases, bundles, explicit_bundles)
    rare = _rare_flag(details)
    projected = len(details) > 7 and details[7] == 1
    return {"name": details[0] or f"ID:{item_id}", "acronym": details[1] or "", "search_aliases": aliases,
            "value": value or 0, "rap": rap or 0,
            "rare": rare,
            "badges": merge_badges(rare, projected,
                                   (routility_badges or {}).get(str(item_id))),
            "demand": details[5] if len(details) > 5 else None,
            "trend": details[6] if len(details) > 6 else None,
            "projected": projected}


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
