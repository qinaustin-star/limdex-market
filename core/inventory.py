"""Live Roblox inventory: paginated collectibles + catalog/thumbnail enrich.

The collectibles endpoint is public for public inventories; private ones
answer 401/403 (surfaced as InventoryError so the UI can say so plainly).
"""
import requests

COLLECTIBLES_URL = ("https://inventory.roblox.com/v1/users/{user_id}"
                    "/assets/collectibles")
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/145.0.0.0 Safari/537.36")


class InventoryError(Exception):
    pass


def fetch_collectibles(user_id, cookie="", fetcher=None, require_hold=False):
    """Every collectible copy [{asset_id, name}] across all pages."""
    get = fetcher or requests.get
    headers = {"User-Agent": BROWSER_UA}
    if cookie:
        headers["Cookie"] = f".ROBLOSECURITY={cookie}"
    out, cursor = [], None
    while True:
        params = {"limit": 100, "sortOrder": "Asc"}
        if cursor:
            params["cursor"] = cursor
        try:
            response = get(COLLECTIBLES_URL.format(user_id=user_id),
                           params=params, headers=headers, timeout=15)
        except Exception as e:
            raise InventoryError(f"inventory request failed: {e}")
        if response.status_code in (401, 403):
            raise InventoryError("private inventory (401/403) - "
                                 "make it public or sync the extension cookie")
        if response.status_code != 200:
            raise InventoryError(f"inventory HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            # a 200 with an HTML body (Roblox interstitial) is not inventory
            raise InventoryError("inventory reply was not JSON")
        if require_hold and (not isinstance(data, dict) or not isinstance(data.get("data"), list)):
            raise InventoryError("inventory data missing")
        for row in data.get("data", []) or []:
            if require_hold and (not isinstance(row, dict) or row.get("assetId") is None):
                raise InventoryError("inventory copy malformed")
            if row.get("assetId") is not None:
                if require_hold and not isinstance(row.get("isOnHold"), bool):
                    raise InventoryError("inventory hold status missing")
                out.append({"asset_id": str(row["assetId"]),
                            "name": row.get("name") or "",
                            "is_on_hold": bool(row.get("isOnHold"))})
        cursor = data.get("nextPageCursor")
        if not cursor:
            return out


def enrich_inventory(collectibles, catalog, thumbs):
    """Copies -> unique-asset cards [{id, name, value, rap, image_url,
    copies, held}].

    `thumbs` is the merged thumbnail map ({str(asset_id): url}).
    """
    from core.catalog import catalog_entry
    cards, order = {}, []
    for row in collectibles or []:
        asset_id = str(row.get("asset_id") or "")
        if not asset_id:
            continue
        if asset_id not in cards:
            entry = catalog_entry(asset_id, catalog) or {}
            cards[asset_id] = {
                "id": asset_id,
                "name": row.get("name") or entry.get("name") or f"ID:{asset_id}",
                "value": entry.get("value", 0),
                "rap": entry.get("rap", 0),
                "rare": entry.get("rare", False),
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
