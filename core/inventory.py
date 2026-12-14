"""Roblox ownership: authenticated assets + bundles, or public assets only."""
import requests

COLLECTIBLES_URL = ("https://inventory.roblox.com/v1/users/{user_id}"
                    "/assets/collectibles")
TRADABLE_ITEMS_URL = "https://trades.roblox.com/v2/users/{user_id}/tradableItems"
PUBLIC_INVENTORY_WARNING = ("Public asset-only inventory: bundles may be missing. "
                            "Sync the extension's Roblox cookie to include bundles.")
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/145.0.0.0 Safari/537.36")


class InventoryError(Exception):
    pass


def _positive_id(value):
    text = str(value)
    if (not text.isascii() or not text.isdigit() or len(text) > 19
            or not 0 < int(text) <= 2**63 - 1):
        raise InventoryError("inventory ID must be a positive numeric ID")
    return str(int(text))


def _tradable_copies(items, seen):
    """Flatten physical instances, never guessing an unknown hold status."""
    out = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("instances"), list):
            raise InventoryError("inventory item instances malformed")
        parent_target = item.get("itemTarget")
        if not isinstance(parent_target, dict) or parent_target.get("itemType") not in ("Asset", "Bundle"):
            raise InventoryError("inventory item target malformed")
        _positive_id(parent_target.get("targetId"))
        for instance in item["instances"]:
            if not isinstance(instance, dict):
                raise InventoryError("inventory copy malformed")
            if not isinstance(instance.get("isOnHold"), bool):
                raise InventoryError("inventory hold status missing or malformed")
            target = instance.get("itemTarget", parent_target)
            if not isinstance(target, dict) or target.get("itemType") not in ("Asset", "Bundle"):
                raise InventoryError("inventory copy target malformed")
            instance_id = instance.get("collectibleItemInstanceId")
            if not isinstance(instance_id, str) or not instance_id.strip() or len(instance_id) > 128:
                raise InventoryError("inventory copy instance ID missing or malformed")
            name = instance.get("itemName") or item.get("itemName") or ""
            if not isinstance(name, str):
                raise InventoryError("inventory copy name malformed")
            row = {"asset_id": _positive_id(target.get("targetId")), "name": name,
                   "is_on_hold": instance["isOnHold"],
                   "is_bundle": target["itemType"] == "Bundle"}
            if instance_id in seen:
                previous = seen[instance_id]
                if any(previous[key] != row[key] for key in ("asset_id", "is_bundle", "is_on_hold")):
                    raise InventoryError("inventory duplicate instance conflicts - refresh again")
                continue
            seen[instance_id] = row
            out.append(row)
    return out


def fetch_collectibles(user_id, cookie="", fetcher=None, require_hold=False):
    """Every copy as a plain list; authenticated v2 includes migrated bundles.

    Without a cookie the legacy public endpoint only covers assets.
    Authenticated errors never fall back to incomplete public inventory.
    """
    user_id = _positive_id(user_id)
    get = fetcher or requests.get
    headers = {"User-Agent": BROWSER_UA}
    if cookie:
        headers["Cookie"] = f".ROBLOSECURITY={cookie}"
    url = (TRADABLE_ITEMS_URL if cookie else COLLECTIBLES_URL).format(user_id=user_id)
    out, cursor = [], None
    seen_cursors, seen_instances = set(), {}
    while True:
        params = ({"limit": 100, "sortBy": "CreationTime", "sortOrder": 2}
                  if cookie else {"limit": 100, "sortOrder": "Asc"})
        if cursor:
            params["cursor"] = cursor
        try:
            response = get(url, params=params, headers=headers, timeout=15,
                           **({"allow_redirects": False} if cookie else {}))
        except Exception:
            raise InventoryError("inventory request failed - retry the refresh") from None
        if response.status_code in (401, 403):
            if cookie:
                raise InventoryError("Roblox inventory authorization failed (401/403) - "
                                     "resync the extension's Roblox cookie")
            raise InventoryError("private inventory (401/403) - "
                                 "make it public or sync the extension cookie")
        if response.status_code != 200:
            raise InventoryError(f"inventory HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            # a 200 with an HTML body (Roblox interstitial) is not inventory
            raise InventoryError("inventory reply was not JSON")
        key = "items" if cookie else "data"
        if not isinstance(data, dict) or not isinstance(data.get(key), list):
            raise InventoryError("inventory data missing")
        if cookie:
            if "userId" in data and _positive_id(data["userId"]) != user_id:
                raise InventoryError("inventory response account mismatch")
            out.extend(_tradable_copies(data[key], seen_instances))
        else:
            for row in data[key]:
                if not isinstance(row, dict) or (require_hold and row.get("assetId") is None):
                    raise InventoryError("inventory copy malformed")
                if row.get("assetId") is not None:
                    if require_hold and not isinstance(row.get("isOnHold"), bool):
                        raise InventoryError("inventory hold status missing")
                    out.append({"asset_id": _positive_id(row["assetId"]),
                                "name": row.get("name") or "",
                                "is_on_hold": bool(row.get("isOnHold"))})
        cursor = data.get("nextPageCursor")
        if cursor is None or cursor == "":
            return out
        if (not isinstance(cursor, str) or len(cursor) > 4096
                or any(ord(char) < 32 or ord(char) == 127 for char in cursor)
                or cursor in seen_cursors):
            raise InventoryError("inventory pagination cursor malformed or repeated")
        seen_cursors.add(cursor)


def enrich_inventory(collectibles, catalog, thumbs, *, routility_aliases=None,
                     routility_badges=None, bundle_ids=(), explicit_bundle_ids=()):
    """Copies -> unique-asset cards [{id, name, value, rap, image_url,
    copies, held, badges}].

    `thumbs` is the merged thumbnail map ({str(asset_id): url}).
    """
    from core.catalog import CatalogLookup
    lookup = CatalogLookup(catalog, routility_aliases=routility_aliases,
                           routility_badges=routility_badges, bundle_ids=bundle_ids,
                           explicit_bundle_ids=explicit_bundle_ids)
    cards, order = {}, []
    for row in collectibles or []:
        asset_id = str(row.get("asset_id") or "")
        if not asset_id:
            continue
        if asset_id not in cards:
            entry = lookup.get(asset_id) or {}
            cards[asset_id] = {
                "id": asset_id,
                "name": row.get("name") or entry.get("name") or f"ID:{asset_id}",
                "acronym": entry.get("acronym", ""),
                "search_aliases": entry.get("search_aliases", []),
                "is_bundle": bool(row.get("is_bundle")),
                "value": entry.get("value", 0),
                "rap": entry.get("rap", 0),
                "rare": entry.get("rare", False),
                "badges": entry.get("badges", []),
                "demand": entry.get("demand"),
                "trend": entry.get("trend"),
                "projected": entry.get("projected", False),
                "image_url": (thumbs or {}).get(asset_id, ""),
                "copies": 0,
                "held": 0,
            }
            order.append(asset_id)
        cards[asset_id]["copies"] += 1
        if row.get("is_on_hold"):
            cards[asset_id]["held"] += 1
    return [cards[asset_id] for asset_id in order]
