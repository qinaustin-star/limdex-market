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
    """itemdetails index 9 (Rare): 1 means rare. -1/0/missing means not."""
    try:
        return details[9] == 1
    except (IndexError, TypeError):
        return False


def search_catalog(query, catalog, limit=100, offset=0):
    """Name-substring or acronym search over the catalog; capped at limit.

    Empty query returns valid rows in catalog order (browse mode), which
    combined with offset pages through the whole catalog.
    Acronym matches when the query equals or extends the acronym
    (case-insensitive), so "cdt"/"tj"/"emp" hit without "e" matching
    half the catalog. Acronym hits rank before name/id hits.

    Returns [{id, name, value, rap, rare}] in catalog order.
    """
    from services.trade_alerter import normalize_item_name
    needle = normalize_item_name(query)
    # Acronym/id matching must use the raw query too: normalize_item_name
    # strips digit groups (pasted prices), so "8brc" -> "brc" and pure-id
    # queries -> "". Digit-led acronyms (8BRC, 8MR) were unfindable.
    raw = (query or "").strip().lower()
    acr_rows, name_rows = [], []
    for item_id, details in (catalog or {}).items():
        if not isinstance(details, list) or len(details) < 4:
            continue
        name = details[0] or ""
        acr_hit = False
        if needle or raw:
            nname = normalize_item_name(name)
            acronym = str(details[1] or "").strip().lower()
            # acronym/id checks use the raw query: needle can be mangled to a
            # single char ("8mr" -> "r"), which prefix-floods every acronym.
            # needle still counts when >= 2 chars for inputs like "(cdt)".
            acr_hit = bool(acronym) and any(
                t == acronym or (len(t) >= 2 and acronym.startswith(t))
                for t in (needle, raw) if t)
            name_hit = ((needle and needle in nname) or (raw and raw in nname)
                        or raw == str(item_id))
            if not (acr_hit or name_hit):
                continue
        rap = details[2] if isinstance(details[2], (int, float)) else 0
        value = details[3] if isinstance(details[3], (int, float)) else 0
        row = {"id": str(item_id), "name": name,
               "value": value or 0, "rap": rap or 0,
               "rare": _rare_flag(details),
               "demand": details[5] if len(details) > 5 else None,
               "trend": details[6] if len(details) > 6 else None,
               "projected": len(details) > 7 and details[7] == 1}
        # acronym hits rank first: a digit-stripped needle ("8mr" -> "mr")
        # otherwise floods the page with name hits before the acronym item.
        # Name rows cap at offset+limit but the scan keeps going so acr
        # hits anywhere in catalog order are still found.
        if acr_hit:
            acr_rows.append(row)
        elif len(name_rows) < offset + limit:
            name_rows.append(row)
        if not (needle or raw) and len(name_rows) >= offset + limit:
            break
    merged = acr_rows + name_rows
    return merged[offset:offset + limit]


def catalog_entry(item_id, catalog):
    """Single catalog row -> {name, value, rap, rare}, or None when unknown."""
    details = (catalog or {}).get(str(item_id))
    if not isinstance(details, list) or len(details) < 4:
        return None
    rap = details[2] if isinstance(details[2], (int, float)) else 0
    value = details[3] if isinstance(details[3], (int, float)) else 0
    return {"name": details[0] or f"ID:{item_id}",
            "value": value or 0, "rap": rap or 0,
            "rare": _rare_flag(details),
            "demand": details[5] if len(details) > 5 else None,
            "trend": details[6] if len(details) > 6 else None,
            "projected": len(details) > 7 and details[7] == 1}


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
