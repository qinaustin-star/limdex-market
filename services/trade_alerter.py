"""Trade alerts from the Rolimon's v2 and RoUtility feeds."""
import io
import json
import math
import os
import re
import time
from collections import Counter
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal, InvalidOperation

import requests
import hashlib

from services.base import BaseService
from core import ad_valuation, discord_connect, rate_limits, routility_ads, state

TRADES_URL = "https://api.rolimons.com/tradeads/v2/getrecentads"
ALERT_INTERVAL = 30
_robux_icon = None
def _robux_img():
    global _robux_icon
    if _robux_icon is None:
        _robux_icon = _badge_img("robux")
    return _robux_icon

_projected_icon = None
def _projected_img():
    """Exact Rolimons item-page projected artwork, bundled for offline rendering."""
    global _projected_icon
    if _projected_icon is None:
        from PIL import Image
        import os
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            'webui', 'projected_icon.png')
        with Image.open(path) as image:
            _projected_icon = image.convert('RGBA').resize((22, 22))
    return _projected_icon


_tag_memo = {}
_badge_memo = {}
_BADGE_NAMES = {"projected", "hyped", "hoarded", "rare", "ultra-rare", "hold", "robux"}


def _badge_img(name):
    if name not in _BADGE_NAMES:
        raise ValueError(f"unsupported badge art: {name!r}")
    if name not in _badge_memo:
        from PIL import Image
        import os
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "webui", "static", "item-badges", name + ".png")
        with Image.open(path) as image:
            _badge_memo[name] = image.convert("RGBA")
    return _badge_memo[name]


def _badge_boxes(count, width=120):
    cols = max(1, (width - 12 + 6) // 30)
    return [(6 + (i % cols) * 30, 6 + (i // cols) * 30,
             30 + (i % cols) * 30, 30 + (i // cols) * 30)
            for i in range(max(0, int(count)))]


def _badge_rail_height(count, width=120):
    if count <= 0:
        return 0
    cols = max(1, (width - 12 + 6) // 30)
    rows = (int(count) + cols - 1) // cols
    return 12 + rows * 24 + (rows - 1) * 6


def _item_badges(item):
    if "badges" in item:
        names = item.get("badges")
        names = names if isinstance(names, (list, tuple)) else ()
    else:
        names = ("projected",) if item.get("is_projected") else ()
    found = set(name for name in names if isinstance(name, str) and
                name in {"projected", "hyped", "hoarded", "rare", "ultra-rare"})
    if "ultra-rare" in found:
        found.discard("rare")
    return [name for name in ("projected", "hyped", "hoarded", "rare", "ultra-rare")
            if name in found]


def _tag_img(name):
    """Real Rolimons tag tile (tradetag{name}-420.png), memoized on success
    only - a failed fetch retries on the next render instead of sticking."""
    if name in _tag_memo:
        return _tag_memo[name]
    im = None
    try:
        from PIL import Image
        url = f"https://www.rolimons.com/images/tradetag{name.lower()}-420.png"
        r = requests.get(url, timeout=8)
        if r.ok:
            im = Image.open(io.BytesIO(r.content))
            im.load()
            im = im.convert("RGBA")
    except Exception:
        return None
    if im is not None:
        _tag_memo[name] = im
    return im
SPECIAL_TAGS = {
    1: "Demand", 2: "Rares", 3: "Robux", 4: "Any",
    5: "Upgrade", 6: "Downgrade", 7: "Rap", 8: "Wishlist",
    9: "Projecteds", 10: "Adds",
}


def normalize_item_name(item_name):
    """Normalize item name for comparison."""
    item_name = re.sub(r"[\(\[].*?[\)\]]", "", item_name)
    item_name = re.sub(r"\d+\.?\d*\s*[kmKM]", "", item_name)
    item_name = re.sub(r"\d{1,3}(,\d{3})*", "", item_name)
    item_name = item_name.strip()
    item_name = " ".join(item_name.split())
    return item_name.lower()


def parse_item_list(text):
    """Config textarea -> normalized item set (skips blanks/comments)."""
    items = set()
    for line in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        name = line.strip()
        if not name or name.startswith("#"):
            continue
        normalized = normalize_item_name(name)
        if normalized:
            items.add(normalized)
    return items


def item_in_list(item_name, item_list):
    if not item_list:
        return False
    normalized = normalize_item_name(item_name)
    return bool(normalized) and normalized in item_list


class ScrapeError(RuntimeError):
    """Scan-stage failure: .stage feeds status, message stays scrub-safe."""
    def __init__(self, stage, message):
        super().__init__(message)
        self.stage = stage


_TAG_IDS = {name.lower(): key for key, name in SPECIAL_TAGS.items()}


def _v2_row(ad):
    """Validate the wire format before sharing valuation with the RoUtility feed."""
    if not isinstance(ad, dict):
        raise ValueError("expected a named trade ad")
    for key in ("id", "player_id", "created_at"):
        if type(ad.get(key)) is not int or ad[key] <= 0:
            raise ValueError("invalid ad identifiers or time")
    if ad["created_at"] > 253402300799:  # Unix seconds through year 9999
        raise ValueError("invalid creation time")
    if not isinstance(ad.get("player_name"), str) or not ad["player_name"].strip():
        raise ValueError("missing player name")
    offer, request = ad["offer"], ad["request"]
    for side in (offer, request):
        if not isinstance(side, dict) or not isinstance(side.get("items"), list):
            raise ValueError("missing items")
        for item in side["items"]:
            if (not isinstance(item, dict) or type(item.get("item_id")) is not int
                    or item["item_id"] <= 0 or type(item.get("item_type")) is not int
                    or item["item_type"] not in (1, 2)):
                raise ValueError("invalid typed item")
    robux = offer.get("robux", 0)
    if type(robux) is not int or not 0 <= robux <= 2**63 - 1 or request.get("robux"):
        raise ValueError("invalid Robux amount")
    tags = request.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise ValueError("invalid request tags")
    if not 1 <= len(offer["items"]) <= 4 or not 1 <= len(request["items"]) + len(tags) <= 4:
        raise ValueError("invalid number of trade slots")
    return [ad["id"], ad["created_at"], ad["player_id"], ad["player_name"],
            {"items": offer["items"], "robux": robux},
            {"items": request["items"], "tags": [_TAG_IDS[tag.lower()] for tag in tags]}]


def _item_entry(item_id, item_details, problems=None, *, v2_bundles=None):
    def reject(reason):
        if problems is not None:
            problems.append({'item_id': item_id, 'reason': reason})
        return None

    typed = v2_bundles is not None
    if typed:
        item_id, item_type = item_id["item_id"], item_id["item_type"]
        if str(item_id) in getattr(item_details, "collisions", ()):
            return reject("ambiguous asset and bundle ID")
        if (str(item_id) in v2_bundles) != (item_type == 2):
            return reject("item type disagrees with the catalog")
    elif item_id in SPECIAL_TAGS:
        return {"name": SPECIAL_TAGS[item_id], "value": 0, "rap": 0, "id": item_id,
                "is_tag": True, "is_projected": False}
    info = item_details.get(str(item_id), [])
    projected_index = 7 if typed else 5
    if not isinstance(info, list) or len(info) <= projected_index:
        return reject('missing required item fields, including projected classification')
    if typed and (not isinstance(info[0], str) or not info[0].strip()):
        return reject("invalid item name")
    flag = info[projected_index]
    if flag is not None and (type(flag) not in (int, float) or flag not in (-1, 0, 1)):
        return reject('invalid projected classification')
    rap, value = (0 if info[2] is None else info[2]), (0 if info[3] is None else info[3])
    try:
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in (rap, value)):
            return reject('invalid RAP/value metadata')
    except OverflowError:
        return reject('RAP/value exceeds supported numeric range')
    is_bundle = item_type == 2 if typed else (len(info) > 9 and type(info[9]) is int and info[9] == 2)
    canonical_id = item_id
    if is_bundle and not typed:
        if len(info) <= 10:
            return reject("missing canonical bundle ID")
        canonical_id = info[10]
        canonical_text = str(canonical_id)
        if (isinstance(canonical_id, bool) or
                not re.fullmatch(r"[1-9][0-9]*", canonical_text)):
            return reject("invalid canonical bundle ID")
        canonical_id = int(canonical_text)
    return {"name": info[0], "value": value if value > 0 else rap,
            "rap": rap, "id": canonical_id, "source_id": item_id,
            "is_tag": False, "is_projected": flag == 1,
            "is_bundle": is_bundle, "thumbnail_id": canonical_id}


def process_trade_ads(trade_ads, item_details, stats=None, *, source=None, v2_bundles=None):
    """Normalize typed v2 rows or internal feed rows. Never guess a missing item type."""
    processed = []
    malformed = 0
    def bad_ad(ad, reason):
        if stats is not None:
            ad_id = ad[0] if isinstance(ad, list) and ad else 'unknown'
            if isinstance(ad, dict) and type(ad.get("id")) is int:
                ad_id = ad["id"]
            stats.setdefault('item_problems', []).append(
                {'ad_id': ad_id, 'side': 'ad', 'item_id': None, 'reason': reason})

    for ad_data in trade_ads or []:
        try:
            if v2_bundles is not None:
                ad_data = _v2_row(ad_data)
            if len(ad_data) < 6:
                malformed += 1
                bad_ad(ad_data, 'missing required ad fields')
                continue
            offer_items, offer_value, offer_rap = [], 0, 0
            offer_problems, request_problems = [], []
            offer_data, request_data = ad_data[4], ad_data[5]
            if offer_data and "items" in offer_data:
                for item_id in offer_data["items"][:4]:
                    entry = _item_entry(item_id, item_details or {}, offer_problems, v2_bundles=v2_bundles)
                    if entry:
                        offer_items.append(entry)
                        offer_value += entry["value"]
                        offer_rap += entry["rap"]
            request_items, request_value, request_rap, request_tags = [], 0, 0, []
            if request_data:
                if "items" in request_data:
                    for item_id in request_data["items"][:4]:
                        entry = _item_entry(item_id, item_details or {}, request_problems, v2_bundles=v2_bundles)
                        if entry:
                            request_items.append(entry)
                            request_value += entry["value"]
                            request_rap += entry["rap"]
                for tag_id in request_data.get("tags", []):
                    if tag_id in SPECIAL_TAGS:
                        request_tags.append(SPECIAL_TAGS[tag_id])
            trade = {"id": ad_data[0], "timestamp": ad_data[1],
                     "player_id": ad_data[2], "player_name": ad_data[3],
                     "offer_items": offer_items, "offer_value": offer_value,
                     "offer_rap": offer_rap,
                      "offer_robux": offer_data.get("robux") if offer_data else None,
                      "incomplete_offer": len(offer_items) != len((offer_data or {}).get('items', [])),
                      "incomplete_request": len(request_items) != len((request_data or {}).get('items', [])),
                      "request_robux": (request_data or {}).get('robux'),
                     "request_items": request_items, "request_value": request_value,
                     "request_rap": request_rap, "request_tags": request_tags,
                     "requesting_adds": ("Adds" in request_tags or any(
                         i["is_tag"] and i["id"] == 10 for i in request_items)),
                     "scraped_at": datetime.now().isoformat()}
            if stats is not None and (trade['incomplete_offer'] or trade['incomplete_request']):
                stats['incomplete'] = stats.get('incomplete', 0) + 1
                for side, problems, raw in (('offering', offer_problems, offer_data),
                                             ('requesting', request_problems, request_data)):
                    for item_id in (raw or {}).get('items', [])[4:]:
                        if v2_bundles is not None:
                            item_id = item_id["item_id"]
                        problems.append({'item_id': item_id, 'reason': 'more than four item slots'})
                    for problem in problems:
                        stats.setdefault('item_problems', []).append(dict(problem, ad_id=ad_data[0], side=side))
            if source:
                trade["source"] = source
                if (offer_data or {}).get("usd"):
                    trade["offer_usd"] = float(offer_data["usd"])
                if (request_data or {}).get("usd"):
                    trade["request_usd"] = float(request_data["usd"])
            if any(not item["is_tag"] for item in request_items) or (
                source == "routility" and (trade["request_robux"] or trade.get("request_usd"))
            ):
                processed.append(trade)
            elif stats is not None:
                stats["tag_only"] = stats.get("tag_only", 0) + 1
        except Exception:
            malformed += 1
            bad_ad(ad_data, 'invalid ad structure or item metadata')
            continue
    if stats is not None:
        stats["malformed"] = malformed
    return processed


def get_trade_signature(trade):
    if trade.get("source") == "routility":
        return ("routility", trade["id"])
    return (str(trade["player_id"]),
            tuple(sorted(item["id"] for item in trade["offer_items"])),
            tuple(sorted(item["id"] for item in trade["request_items"])),
            trade.get("offer_robux", 0) or 0)


def _request_cost(trade):
    return trade["request_value"] + (
        (trade.get("request_robux") or 0)
        if trade.get("source") == "routility" and trade.get("value_basis") != ad_valuation.USD_BASIS
        else 0)


def analyze_trade(trade, min_profit_percent):
    try:
        cost = _request_cost(trade)
        value_difference = trade["offer_value"] - cost
        rap_difference = trade["offer_rap"] - trade["request_rap"]
        robux_value = ((trade["offer_robux"] or 0) * 0.7
                       if trade.get("value_basis") != ad_valuation.USD_BASIS else 0)
        value_difference += robux_value
        if cost > 0:
            profit_percentage = (value_difference / cost) * 100
        else:
            profit_percentage = float("inf") if value_difference > 0 else 0
        return {"value_difference": value_difference, "rap_difference": rap_difference,
                "profit_percentage": profit_percentage, "robux_value": robux_value,
                "profit": value_difference,
                "is_good_deal": profit_percentage >= min_profit_percent}
    except Exception:
        return None


def format_value(value):
    if value == 0:
        return "0"
    if value >= 1000000:
        return f"{value/1000000:.1f}m"
    if value >= 1000:
        return f"{value/1000:.1f}k"
    return str(value)


def _inventory_match(trade, inventory, require_all):
    """Selected copies are availability limits, not exact requested amounts.

    The service supplies a Counter of Rolimons IDs. An iterable of IDs also
    works; each occurrence supplies one copy. Tags never consume copies.
    """
    available = (inventory if isinstance(inventory, Counter)
                 else Counter(str(item_id) for item_id in inventory))
    requested = Counter(str(item["id"]) for item in trade["request_items"]
                        if not item["is_tag"])
    matched = requested.keys() & available.keys()
    if not matched or any(requested[item_id] > available[item_id]
                          for item_id in matched):
        return False
    return not require_all or requested.keys() <= available.keys()


def _filters_normalize(raw):
    """config value_filters -> {id_str: (min|None, max|None)}; drops malformed."""
    def _num(x):
        if x is None or (isinstance(x, str) and not x.strip()):
            return None
        if isinstance(x, bool):
            raise ValueError
        x = float(x)
        if not math.isfinite(x) or x < 0:
            raise ValueError
        return x
    out = {}
    for k, v in (raw.items() if isinstance(raw, dict) else ()):
        if not isinstance(v, dict):
            continue
        try:
            lo, hi = _num(v.get("min")), _num(v.get("max"))
        except (TypeError, ValueError, OverflowError):
            continue
        if (lo is None and hi is None) or (lo is not None and hi is not None
                                         and lo > hi):
            continue
        out[str(k)] = (lo, hi)
    return out


def _range_ok(trade, inventory, wanted, filters):
    """Per-item value-range gate. filters = {id_str: (min|None, max|None)}.

    A single filtered item in the trade checks the total on the opposite
    side: a filtered *wanted* item being offered means their request_value
    must be in range; a filtered *inventory* item being requested means their
    offer_value must be in range. Two or more filtered items anywhere in the
    trade bypass the gate entirely."""
    if not filters:
        return True
    offer_ids = {str(i["id"]) for i in trade["offer_items"] if not i["is_tag"]}
    request_ids = {str(i["id"]) for i in trade["request_items"] if not i["is_tag"]}
    present = (offer_ids | request_ids) & set(filters) & (set(inventory) | set(wanted))
    if len(present) != 1:
        return True
    fid = next(iter(present))
    lo, hi = filters[fid]
    totals = []
    if fid in offer_ids and fid in wanted:
        totals.append(_request_cost(trade))
    if fid in request_ids and fid in inventory:
        totals.append(trade["offer_value"])
    return all((lo is None or t >= lo) and (hi is None or t <= hi)
               for t in totals)


def _applicable_item_ranges(trade, ctx):
    filters = ctx.get("item_filters") or {}
    for side, picks, opposite in (("offer", ctx["wanted"], "request"),
                                 ("request", ctx["inventory"], "offer")):
        ids = {str(item["id"]) for item in trade[side + "_items"] if not item["is_tag"]}
        yield from ((filters[item_id], opposite) for item_id in ids
                    if item_id in picks and item_id in filters)


def _item_range_error(trade, ctx, *, ranges=None):
    """Evaluate each matching item's range in its own units."""
    if ranges is None:
        ranges = _applicable_item_ranges(trade, ctx)
    rate = ctx.get("usd_per_1000_robux")
    totals = {}
    for (basis, lo, hi), side in ranges:
        key = (side, basis)
        if key not in totals:
            needs_rate = ad_valuation.needs_robux_rate(trade, basis, sides=(side,))
            if needs_rate and not rate:
                return "missing USD per 1,000 Robux"
            rated = (trade if basis == ad_valuation.DEFAULT_BASIS and not needs_rate else
                     ad_valuation.price_trade(trade, basis, ctx.get("prices", {}), rate, sides=(side,)))
            if rated is None:
                return "missing item valuation"
            totals[key] = _request_cost(rated) if side == "request" else rated["offer_value"]
        value = totals[key]
        if (lo is not None and value < lo) or (hi is not None and value > hi):
            return "filtered"
    return None


def _side_ratio_ok(trade, inventory, wanted, max_side_ratio):
    # adds cap: each side is judged against its anchor on its own side -
    # their whole offer can't exceed N% of the watched items in it (buying),
    # and their whole request can't exceed N% of my owned items in it
    # (selling); items neither watched nor owned only sit in the numerators.
    if not max_side_ratio or max_side_ratio <= 0:
        return True
    wv = sum(i["value"] for i in trade["offer_items"]
             if not i["is_tag"] and str(i["id"]) in wanted)
    iv = sum(i["value"] for i in trade["request_items"]
             if not i["is_tag"] and str(i["id"]) in inventory)
    cap = max_side_ratio / 100
    return not ((wv and trade["offer_value"] > wv * cap) or
                (iv and _request_cost(trade) > iv * cap))


def should_alert_trade(trade, inventory, wanted, require_all, avoid_projected,
                       filters=None, include_requesting_adds=True,
                       max_side_ratio=0):
    if trade.get('incomplete_offer') or trade.get('incomplete_request'):
        return False
    if not include_requesting_adds and trade.get("requesting_adds"):
        return False
    if avoid_projected and any(item.get("is_projected") for item in trade["offer_items"]):
        return False
    if not (_inventory_match(trade, inventory, require_all) or any(
            not item["is_tag"] and str(item["id"]) in wanted
            for item in trade["offer_items"])):
        return False
    return (_range_ok(trade, inventory, wanted, filters)
            and _side_ratio_ok(trade, inventory, wanted, max_side_ratio))




def matching_request_alternatives(trade, inventory, wanted, require_all,
                                  avoid_projected, filters=None,
                                  include_requesting_adds=True, max_side_ratio=0,
                                  *, enabled=False, tolerance_pct=10.0):
    """Find individually qualifying selected requests without changing the ad."""
    if enabled is not True or require_all or trade.get('request_robux') or trade.get('request_usd') or trade.get('incomplete_offer'):
        return []
    if not include_requesting_adds and trade.get('requesting_adds'):
        return []
    if avoid_projected and any(i.get('is_projected') for i in trade['offer_items']):
        return []
    items = [i for i in trade['request_items'] if not i['is_tag']]
    ids = [str(i['id']) for i in items]
    if len(items) < 2 or len(set(ids)) != len(ids) or trade.get('incomplete_request'):
        return []
    values = [i.get('value') for i in items]
    try:
        if any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in values):
            return []
        if type(tolerance_pct) not in (int, float) or not math.isfinite(tolerance_pct) or tolerance_pct < 0:
            return []
    except OverflowError:
        return []
    if max(values) > min(values) * (1 + tolerance_pct / 100):
        return []
    matches = []
    for entry, item_id in zip(items, ids):
        if item_id not in inventory:
            continue
        candidate = dict(trade, request_items=[entry], request_value=entry['value'],
                         request_rap=entry.get('rap', 0))
        if should_alert_trade(candidate, {item_id}, set(), False, avoid_projected,
                              filters, include_requesting_adds, max_side_ratio):
            matches.append(item_id)
    return matches


def _img_for(item_id, is_bundle=False):
    try:
        from PIL import Image
        from core import thumbs as _thumbs, imgcache as _img
        urls = (_thumbs.fetch_thumbnails([item_id], bundle_ids={str(item_id)})
                if is_bundle else _thumbs.fetch_thumbnails([item_id]))
        url = urls.get(str(item_id))
        path = _img.get(url) if url else None
        if path:
            with Image.open(path) as im:
                return im.convert("RGBA")
    except Exception:
        return None


def _avatar_for(player_id):
    try:
        r = requests.get("https://thumbnails.roblox.com/v1/users/avatar-headshot",
                         params={"userIds": player_id, "size": "48x48",
                                 "format": "Png", "isCircular": "false"}, timeout=8)
        url = (r.json().get("data") or [{}])[0].get("imageUrl")
        from PIL import Image
        from core import imgcache as _img
        path = _img.get(url) if url else None
        if path:
            im = Image.open(path); im.load()
            return im.convert("RGBA")
    except Exception:
        return None


def _format_usd(value):
    if value is None:
        return "—"
    text = str(value)
    if not text or any(c not in "0123456789." for c in text) or text.count(".") > 1:
        return "—"
    whole, dot, fraction = text.partition(".")
    if not whole or (fraction and not fraction.isdigit()):
        return "—"
    whole = f"{int(whole):,}"
    return "$" + whole + "." + (fraction or "").ljust(2, "0") if dot else "$" + whole + ".00"


def _format_estimate(value, unit):
    if value is None:
        return "—"
    if unit == "usd":
        return _format_usd(value)
    try:
        amount = Decimal(str(value))
        if not amount.is_finite():
            return "—"
        return f"{int(amount):,}" if amount == amount.to_integral_value() else f"{amount:,.2f}"
    except (InvalidOperation, ValueError):
        return "—"


def render_trade_card(trade, wanted=(), inventory=(), totals=True,
                      header=True, badge="", match=""):
    """Rolimons trade-ad card -> PNG bytes (mirrors rolimons.com/trades).

    Fixed 4 cells per side - items and tags share the grid, numeric Robux is
    a totals row under its own side, never a tile. Missing required art
    (item, tag, or avatar for a real player) aborts the render: callers log
    and skip rather than post a degraded name-only card."""
    from PIL import Image, ImageDraw, ImageFont
    try:
        fb = ImageFont.truetype("segoeuib.ttf", 16)
        fl = ImageFont.truetype("segoeui.ttf", 12)
        fg = ImageFont.truetype("segoeuib.ttf", 14)
    except OSError:
        fb = fl = fg = ImageFont.load_default()
    offer = trade["offer_items"]
    seen = {str(i["name"]).lower() for i in trade["request_items"] if i["is_tag"]}
    request = list(trade["request_items"])
    for t in trade.get("request_tags", []):
        if str(t).lower() in seen:
            continue
        seen.add(str(t).lower())
        request.append({"name": t, "id": 0, "is_tag": True,
                        "is_projected": False, "value": 0, "rap": 0})
    if len(offer) > 4 or len(request) > 4:
        raise ValueError("trade card is limited to 4 cells per side")
    item_badges = {id(item): _item_badges(item) for item in offer + request
                   if not item.get("is_tag")}
    cell, gap, pad = 120, 10, 18
    col_w = 4 * cell + 3 * gap
    hh = 46 if header else 0
    offer_robux = trade.get("offer_robux") or 0
    request_robux = trade.get("request_robux") or 0
    pricing = trade.get("pricing") or {}
    usd_addon = bool(pricing.get("usd_available")) and pricing.get("display_unit") != "usd"
    tot_h = (66 if (offer_robux or request_robux) else 44) if totals else 10
    if totals and usd_addon:
        tot_h += 18
    badge_h = max((_badge_rail_height(len(names), cell)
                   for names in item_badges.values()), default=0)
    W = pad * 2 + col_w + 40 + col_w
    H = pad + hh + 30 + cell + badge_h + tot_h + pad
    im = Image.new("RGB", (W, H), (28, 30, 38))
    d = ImageDraw.Draw(im)
    if header:
        pid = trade.get("player_id") or 0
        if pid:
            av = _avatar_for(pid)
            if av is None:
                raise RuntimeError(f"avatar art unavailable for player {pid}")
            av = av.resize((38, 38))
            im.paste(av, (pad, pad), av)
        d.text((pad + 48, pad + 2), str(trade["player_name"]),
               font=fb, fill=(240, 240, 245))

    if badge:
        bw = d.textlength(badge, font=fb)
        d.text((W - pad - bw, pad + 10), badge, font=fb, fill=(88, 205, 105))

    def _side(items, x0, heading, value, rap, match_ids=(), mark=None, totals=True,
              cw=None, robux=0, value_label="Value", value_unit="value"):
        cw = cw or col_w
        d.text((x0 + (cw - d.textlength(heading, font=fb)) / 2, pad + hh + 4),
               heading, font=fb, fill=(232, 234, 240))
        for i in range(4):
            x, y = x0 + i * (cell + gap), pad + hh + 34
            d.rounded_rectangle([x, y, x + cell, y + cell], radius=10, fill=(38, 41, 51))
            if i >= len(items):
                continue
            it = items[i]
            if it["is_tag"]:
                pic = _tag_img(str(it["name"]))
                if pic is None:
                    raise RuntimeError(f"tag art unavailable: {it['name']}")
                pic = pic.copy()  # never mutate the memoized tile
                pic.thumbnail((cell - 6, cell - 6))
                im.paste(pic, (x + (cell - pic.width) // 2,
                               y + (cell - pic.height) // 2), pic)
                continue
            target = it.get('thumbnail_id', it['id'])
            pic = _img_for(target, is_bundle=True) if it.get('is_bundle') else _img_for(target)
            if pic is None:
                raise RuntimeError(f"item art unavailable: {it['id']}")
            pic.thumbnail((cell - 12, cell - 12))
            im.paste(pic, (x + (cell - pic.width) // 2,
                           y + (cell - pic.height) // 2), pic)
            if mark and not it["is_tag"] and str(it["id"]) in match_ids:
                col = (255, 190, 60) if mark == "\u2605" else (88, 205, 105)
                d.ellipse([x + cell - 26, y + 6, x + cell - 6, y + 26], fill=(18, 19, 25))
                d.text((x + cell - 21, y + 6), mark, font=fg, fill=col)
            for name, (bx1, by1, bx2, by2) in zip(item_badges.get(id(it), []),
                                                  _badge_boxes(len(item_badges.get(id(it), [])), cell)):
                icon = _badge_img(name).resize((18, 18))
                im.paste(icon, (x + bx1 + 3, y + cell + by1 + 3), icon)
        if totals:
            nums = [_format_estimate(value, value_unit), f"{rap:,}"]
            labels = [value_label, "RAP"]
            if usd_addon:
                usd_value = pricing.get("offer_usd" if heading == "Offering" else "request_usd")
                labels.append("USD")
                nums.append(_format_usd(usd_value))
            if robux:
                nums.append(f"{robux:,}")
            labw = max(d.textlength(l, font=fl) for l in labels)
            numw = max(d.textlength(n, font=fg) for n in nums)
            bw = labw + 8 + numw
            bx = x0 + (cw - bw) / 2
            nx = bx + labw + 8
            base_rows = [(value_label, nums[0]), ("RAP", nums[1])]
            if usd_addon:
                base_rows.append(("USD", nums[2]))
            for j, (lab, num) in enumerate(base_rows):
                ly = y + cell + badge_h + 12 + j * 18
                d.text((bx + labw - d.textlength(lab, font=fl), ly), lab,
                       font=fl, fill=(150, 153, 164))
                d.text((nx, ly - 2), num, font=fg, fill=(88, 205, 105))
            if robux:
                ly = y + cell + badge_h + 12 + (3 if usd_addon else 2) * 18
                ri = _robux_img().resize((14, 14))
                im.paste(ri, (int(bx + labw - 16), ly + 1), ri)
                # The Robux amount remains the actual integer recipe amount.
                d.text((nx, ly - 2), nums[-1], font=fg, fill=(240, 240, 245))

    display_source = pricing.get("display_source", "Value")
    offer_display = pricing.get("offer_display_value", trade["offer_value"])
    request_display = pricing.get("request_display_value", trade["request_value"])
    value_unit = pricing.get("display_unit", "value")
    _side(offer, pad, "Offering", offer_display, trade["offer_rap"],
          wanted, None, totals=totals, cw=col_w, robux=offer_robux,
          value_label=display_source, value_unit=value_unit)
    _side(request, pad + col_w + 40, "Requesting", request_display,
          trade["request_rap"], inventory, None, totals=totals, cw=col_w,
          robux=request_robux, value_label=display_source, value_unit=value_unit)
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def _cv2_trade(trade, analysis, inventory, wanted, min_profit, avoid_projected,
               user_id, card_name=None, alternative_ids=None):
    """Whole-card Components V2 alert: mention text, the rendered card as a
    media gallery, action buttons. card_name is required - an alert without
    its rendered card is never sent."""
    if not card_name:
        raise ValueError("card_name required - the rendered card must "
                         "accompany every alert")
    inner = ([{"type": 10, "content": f"<@{user_id}>"}] if user_id else [])
    if cash := ad_valuation.cash_caption(trade):
        inner.append({"type": 10, "content": cash})
    if alternative_ids:
        selected = set(alternative_ids)
        names = [re.sub(r'([\\`*_{}\[\]()#+.!|>~])', r'\\\1', str(i['name']).replace('@', '@\u200b'))
                 for i in trade['request_items'] if str(i['id']) in selected]
        inner.append({'type': 10, 'content': 'Possible alternatives: ' + ', '.join(names)[:1500]})
    inner.append({"type": 12, "items":
                  [{"media": {"url": "attachment://" + card_name}}]})
    inner.append({"type": 1, "components": [
        ({"type": 2, "style": 5, "label": "RoUtility Trade Ads",
          "url": routility_ads.ORIGIN + "/trade-ads"}
         if trade.get("source") == "routility" else
         {"type": 2, "style": 5, "label": "Rolimons Profile",
          "url": f"https://www.rolimons.com/player/{trade['player_id']}"}),
        {"type": 2, "style": 5, "label": "Send Trade",
         "url": f"https://www.roblox.com/users/{trade['player_id']}/trade"}]})
    return {"flags": 32768,
            "allowed_mentions": {"parse": [],
                                 "users": [user_id] if user_id else []},
            "components": [{"type": 17, "accent_color":
                             3066993,
                            "components": inner}]}


def send_trade_alert(webhook_url, discord_user_id, trade, analysis, inventory, wanted,
                     require_all, min_profit_percent, avoid_projected,
                     bot_token="", bot_channel="", service=None, alternative_ids=None):
    """Post the alert to the selected Discord channel (Components V2 + rendered card).

    webhook_url is kept for signature compatibility and never used. Render
    and post failures propagate so the caller logs them; returns False only
    when the destination is missing, True on a delivered post."""
    if service is not None and service._stop_event.is_set():
        return False
    if not (bot_token and bot_channel):
        return False
    inv_m = _inventory_match(trade, inventory, require_all)
    wan_m = any(not i["is_tag"] and str(i["id"]) in wanted
                for i in trade["offer_items"])
    _match = " ".join(x for x in ["Inventory" if inv_m else "",
                                  "Wanted" if wan_m else ""] if x)
    png = render_trade_card(trade, wanted, inventory, match=_match)
    if not png:
        raise RuntimeError("trade card render produced no image")
    files = {"files[0]": ("trade.png", png, "image/png")}
    payload = _cv2_trade(trade, analysis, inventory, wanted,
                         min_profit_percent, avoid_projected,
                         discord_user_id, "trade.png", alternative_ids=alternative_ids)
    from core import discord_bot
    def _post():
        boundary = (service._send_boundary() if service is not None
                    else nullcontext(True))
        with boundary as admitted:
            if not admitted:
                return None
            return discord_bot.post(bot_token, bot_channel, payload, files)
    result = _post()
    if result is None:
        return False
    ok, status, wait = result
    if status == 429:
        wait = rate_limits.number(wait)
        if wait is None:
            raise discord_bot.DeliveryUnknown("Unrecognized alert rejection; no automatic retry")
        if service is not None:
            service._stats["activity"] = "Discord notification cooldown"
            service.log(f"Discord notification cooldown: {wait:.1f}s")
            service.sleep(max(wait, 0.25))
        else:
            time.sleep(max(wait, 0.25))
        result = _post()
        if result is None:
            return False
        ok, status, wait = result
    if not ok:
        if status >= 500 or (status == 429 and rate_limits.number(wait) is None):
            raise discord_bot.DeliveryUnknown("Alert delivery unknown; no automatic retry")
        raise discord_bot.Rejected(status)
    return True


class TradeAlertsService(BaseService):
    NAME = "alerts"

    def __init__(self):
        super().__init__()
        self._uncertain_alerts = set()
        self._blocked_notifications = set()
        self.processed_ads = set()
        self._hold_cache = {}
        self._hold_known = {}
        self._hold_cache_source = {}
        self._hold_rates = {}
        self._pending_holds = {}
        self._routility_since = 0
        self._routility_seen = {}

    def _load_routility_seen(self):
        try:
            with open(state.store_path("routility-alerted.json"), encoding="utf-8") as source:
                saved = json.load(source)
            if isinstance(saved, dict):
                cutoff = time.time() - 7 * 86400
                self._routility_seen = {key: stamp for key, stamp in saved.items()
                                        if type(stamp) in (int, float) and cutoff <= stamp <= time.time()}
        except (OSError, ValueError):
            pass

    def _save_routility_seen(self, ad_id):
        self._routility_seen[ad_id] = time.time()
        if len(self._routility_seen) > 10000:
            del self._routility_seen[min(self._routility_seen, key=self._routility_seen.get)]
        try:
            path = state.store_path("routility-alerted.json")
            with open(path + ".tmp", "w", encoding="utf-8") as target:
                json.dump(self._routility_seen, target)
            os.replace(path + ".tmp", path)
        except OSError:
            self.log("Could not save RoUtility alert history")

    def _scrape_routility(self):
        from core.catalog import bundle_ids, get_catalog
        rows = routility_ads.fetch_ads(self._routility_since, self._stop_event.is_set)
        if not rows or self._stop_event.is_set():
            return []
        tags = {name.lower(): key for key, name in SPECIAL_TAGS.items()}
        details = get_catalog()
        ads = [parsed for row in rows if (parsed := routility_ads.normalize_ad(row, tags, include_cash=True))]
        item_ids = {str(item) for ad in ads for side in ad[4:] for item in side["items"]}
        if item_ids.difference(details):
            aliases = {legacy: canonical for canonical, legacy in routility_ads.bundle_item_ids().items()}
            ads = [parsed for row in rows if (parsed := routility_ads.normalize_ad(
                row, tags, aliases, include_cash=True))]
            item_ids.update(aliases.get(item, item) for item in tuple(item_ids))
        # The v3 catalog stores demand at index 5 and projected at index 7.
        # Adapt only referenced rows to the internal feed format.
        bundles = bundle_ids()
        details = {key: row[:5] + [row[7], None, None, None, 2 if key in bundles else 1, key]
                   for key in item_ids if isinstance(row := details.get(key), list) and len(row) >= 8}
        trades = process_trade_ads(ads, details, source="routility")
        if ads:
            self._routility_since = max(self._routility_since, max(ad[1] for ad in ads) - 900)
        return trades

    def _scan_feeds(self, cfg):
        rolimons = cfg.get("rolimons_enabled", True)
        routility = cfg.get("routility_enabled", False)
        trades, errors = [], []
        scans = []
        if rolimons and (not routility or not rate_limits.remaining(("rolimons_web",))):
            scans.append('rolimons')
        elif rolimons:
            errors.append("Rolimons cooling down")
        if routility and not self._stop_event.is_set():
            if rate_limits.remaining(routility_ads.FEED_SCOPE):
                errors.append("RoUtility cooling down")
            else:
                scans.append('routility')

        def scan(site):
            if self._stop_event.is_set():
                return [], ''
            if site == 'rolimons':
                try:
                    return self.scrape(), ''
                except ScrapeError as exc:
                    if not routility:
                        raise
                    self.log(f"Rolimons scan failed ({exc.stage}): {exc}")
                    return [], 'Rolimons reconnecting'
            try:
                return self._scrape_routility(), ''
            except (requests.RequestException, ValueError) as exc:
                self.log(f"RoUtility scan failed ({type(exc).__name__})")
                return [], 'RoUtility reconnecting'

        if len(scans) > 1:
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix='alert-feed') as workers:
                pending = [workers.submit(scan, site) for site in scans]
                results = [future.result() for future in pending]
        else:
            results = [scan(site) for site in scans]
        for rows, error in results:
            trades.extend(rows)
            if error:
                errors.append(error)
        if errors:
            self._stats["errors"] = self._stats.get("errors", 0) + 1
        return trades, " · ".join(errors)

    def _hold_get(self, url, **kwargs):
        """Pace every page and share source cooldowns across all players."""
        from core.inventory import InventoryError
        from urllib.parse import urlsplit
        host = urlsplit(url).hostname
        roblox_hosts = ("inventory.roblox.com", "trades.roblox.com")
        if host not in (*roblox_hosts, "api.rolimons.com"):
            raise InventoryError("unexpected hold source")
        source = "roblox" if host in roblox_hosts else "rolimons"
        rate = self._hold_rates.setdefault(source, {"next": 0, "until": 0, "failures": 0})
        now = time.monotonic()
        if now < rate["until"]:
            raise InventoryError("hold source cooling down")
        self.sleep(max(0, rate["next"] - now))
        if self._stop_event.is_set():
            raise InventoryError("stopped")
        rate["next"] = time.monotonic() + 1.1
        response = self._http().get(url, **kwargs)
        headers = rate_limits.headers_of(getattr(response, "headers", {}))
        if headers.get("cf-mitigated", "").lower() == "challenge":
            raise InventoryError("hold source blocked by challenge")
        now = time.monotonic()
        # Preserve this hold path's existing Roblox relative-reset policy;
        # no reset-unit assumption is made for the Rolimons API fallback.
        profile = "roblox_open_cloud" if source == "roblox" else "retry_after_only"
        if response.status_code == 429:
            rate["failures"] += 1
            delay, _ = rate_limits.rate_delay(profile, 429, headers,
                fallback_delay=min(900, 60 * 2 ** min(rate["failures"] - 1, 4)))
            rate["until"] = now + max(1, delay)
            raise InventoryError("hold source rate limited")
        if response.status_code == 200:
            rate["failures"] = 0
        delay, _ = rate_limits.rate_delay(profile, response.status_code, headers)
        if delay is not None:
            rate["until"] = now + delay
        return response

    def _held_items(self, player_id):
        """Return held asset IDs, or None when hold status is unknown."""
        from core import inventory, config
        now = time.monotonic()
        cached = self._hold_cache.get(str(player_id))
        if cached and now - cached[0] < 180:
            return cached[1]
        source = None
        try:
            cookie = (config.ensure_ready().get("poster") or {}).get("roblox_cookie") or ""
            rows = inventory.fetch_collectibles(player_id, cookie, fetcher=self._hold_get, require_hold=True)
            known = {row["asset_id"] for row in rows}
            held = {row["asset_id"] for row in rows if row.get("is_on_hold")}
            source = "roblox"
        except Exception:
            try:
                response = self._hold_get(
                    f"https://api.rolimons.com/players/v1/playerassets/{int(player_id)}",
                    timeout=15)
                response.raise_for_status()
                data = response.json()
                if not data.get("success") or data.get("playerPrivacyEnabled"):
                    raise ValueError("inventory unavailable")
                assets, holds = data.get("playerAssets"), data.get("holds")
                if not isinstance(assets, dict) or not isinstance(holds, list):
                    raise ValueError("hold data unavailable")
                hold_ids = {str(value) for value in holds}
                held = {str(asset) for asset, copies in assets.items()
                        if any(str(copy) in hold_ids for copy in copies)}
                if not hold_ids.issubset({str(copy) for copies in assets.values() for copy in copies}):
                    raise ValueError("unmapped held copies")
                known = {str(asset) for asset in assets}
                source = "rolimons"
            except Exception:
                held, known = None, set()
        # Bound memory independently of the ad dedupe set.
        expired = [key for key, value in self._hold_cache.items() if now - value[0] >= 180]
        for key in expired:
            self._hold_cache.pop(key, None)
            self._hold_known.pop(key, None)
            self._hold_cache_source.pop(key, None)
        self._hold_cache[str(player_id)] = (time.monotonic(), held)
        self._hold_known[str(player_id)] = known
        self._hold_cache_source[str(player_id)] = source
        return held

    def _hold_blocked(self, trade, ctx):
        signature = get_trade_signature(trade) if "request_items" in trade else None
        scope = ctx.get("hold_scope", "off")
        if scope not in ("all", "watched"):
            return False
        items = {str(item["id"]) for item in trade["offer_items"]
                 if not item["is_tag"] and (scope == "all" or str(item["id"]) in ctx["wanted"])}
        if not items:
            return False
        held = self._held_items(trade["player_id"])
        known = self._hold_known.get(str(trade["player_id"]))
        if self._hold_cache_source.get(str(trade["player_id"])) == "rolimons":
            source_to_canonical = {
                str(item["source_id"]): str(item["id"])
                for side in ("offer_items", "request_items")
                for item in trade[side]
                if not item["is_tag"] and item.get("is_bundle")
            }
            held = ({source_to_canonical.get(str(item_id), str(item_id))
                     for item_id in held} if held is not None else None)
            known = {source_to_canonical.get(str(item_id), str(item_id))
                     for item_id in (known or set())}
        if held is None or (known is not None and not items.issubset(known)):
            self.log("hold status unknown - alerting normally")
            self._pending_holds.pop(signature, None)
            return False
        blocked = bool(items & held)
        if blocked and signature is not None:
            self._pending_holds[signature] = {"items": items, "seen": time.monotonic()}
        elif not blocked:
            self._pending_holds.pop(signature, None)
        return blocked

    def _prune_pending(self, trades):
        # Exact signatures guarantee every scoped item still survives. Mutated
        # ads are fresh candidates, never replays of a saved pending payload.
        current = {get_trade_signature(trade) for trade in trades}
        now = time.monotonic()
        self._pending_holds = {key: value for key, value in self._pending_holds.items()
                               if key in current and now - value["seen"] <= 900}

    def _remember(self, signature):
        # the seen-set grew unbounded over long runs; past this cap the
        # possible re-alert of an ancient trade beats a memory leak
        if len(self.processed_ads) >= 50000:
            self.processed_ads.clear()
        self.processed_ads.add(signature)

    def _cfg(self):
        from core import config as core_config
        return core_config.ensure_ready().get("trade_alerts", {})

    def _http(self):
        from rolimons_api import trade_ad_session
        return trade_ad_session()

    def _public_get(self, url, *, timeout):
        session = self._http()
        try:
            response = session.get(url, timeout=timeout, allow_redirects=False)
            if url != TRADES_URL and response.status_code != 200:
                raise requests.RequestException("catalog unavailable")
            return response
        finally:
            session.close()

    def _catalog(self):
        from core import catalog
        details = catalog.get_catalog(fetcher=self._public_get)
        return details, catalog.catalog_bundles(details)

    def _report_data_warning(self, stats):
        count = stats.get('incomplete', 0) + stats.get('malformed', 0)
        if not count and not stats.get('source_error'):
            self._stats.pop('data_warning', None)
            return
        message = ("WARNING: Trade ads or item details could not be read. This scan was skipped; "
                   "alerts may be missed. Will retry next scan." if stats.get('source_error') else
                   f"WARNING: {count} trade ad(s) skipped because item/ad data was missing or invalid. "
                   "Some alerts may be missed. See the activity log for ad/item IDs and reasons.")
        self._stats['data_warning'] = message
        self.log(message)
        for problem in stats.get('item_problems', []):
            ad_id, item_id = repr(problem['ad_id'])[:80], repr(problem['item_id'])[:80]
            self.log(f"WARNING: skipped ad {ad_id}, {problem['side']} item {item_id}: {problem['reason']}")

    def scrape(self):
        scope = ("rolimons_web",)
        if rate_limits.remaining(scope) > 0:
            self._stats["activity"] = "Rolimons request cooldown"
        if not rate_limits.wait_ready(scope, stop_check=self._stop_event.is_set, sleep=self.sleep):
            raise ScrapeError("stopped", "scan stopped")
        self._stats["scan_state"] = "fetching"
        for k in ("last_http_status", "retry_after", "malformed"):
            self._stats.pop(k, None)
        try:
            response = self._public_get(TRADES_URL, timeout=15)
        except Exception:
            raise ScrapeError("fetch", "trade ads fetch failed")
        self._stats["last_http_status"] = response.status_code
        headers = rate_limits.headers_of(getattr(response, "headers", {}))
        if headers.get("cf-mitigated", "").lower() == "challenge":
            raise ScrapeError("blocked", "Rolimons request blocked by challenge")
        delay, basis = rate_limits.rate_delay("rolimons_web", response.status_code, headers,
            fallback_delay=rate_limits.backoff(ALERT_INTERVAL, self._stats.get("scrape_errors", 0)))
        if delay is not None:
            rate_limits.defer(scope, max(0.25, delay) if response.status_code == 429 else delay)
            self._stats["retry_after"] = delay
            self.log(f"Rolimons request cooldown: {delay:.1f}s ({basis})")
        self.dlog(f"scrape HTTP {response.status_code}, {len(response.text)} chars")
        if response.status_code == 403:
            raise ScrapeError("blocked",
                              "Rolimons request forbidden (HTTP 403)")
        if response.status_code != 200:
            raise ScrapeError("http", f"trade ads HTTP {response.status_code}")
        self._stats["last_fetch_at"] = time.time()
        try:
            payload = json.loads(response.text)
        except (ValueError, RecursionError):
            payload = None
        if not isinstance(payload, dict) or payload.get("success") is False or "trade_ads" not in payload:
            self._report_data_warning({"source_error": True})
            raise ScrapeError("extraction", "trade ads missing from API response")
        ads = payload["trade_ads"]
        if not isinstance(ads, list):
            self._report_data_warning({"source_error": True})
            raise ScrapeError("schema", "trade ads is not a list")
        if self._stop_event.is_set():
            raise ScrapeError("stopped", "scan stopped")
        try:
            details, bundles = self._catalog() if ads else ({}, set())
        except Exception:
            self._report_data_warning({"source_error": True})
            raise ScrapeError("fetch", "item catalog unavailable") from None
        if not isinstance(details, dict) or not isinstance(bundles, (set, frozenset)):
            self._report_data_warning({"source_error": True})
            raise ScrapeError("schema", "invalid item catalog")
        if ads and not details:
            self._report_data_warning({"source_error": True})
            raise ScrapeError("extraction", "item catalog empty for non-empty ads")
        stats = {}
        trades = process_trade_ads(ads, details, stats, v2_bundles=bundles)
        self._report_data_warning(stats)
        if stats.get("malformed"):
            self.log(f"warning: {stats['malformed']} ad(s) failed to parse "
                     f"- Rolimons may have changed the API schema")
            self._stats["malformed"] = stats["malformed"]
        else:
            self._stats.pop("malformed", None)
        if ads and stats.get("malformed", 0) >= len(ads):
            raise ScrapeError("schema", "every ad failed to parse")
        self._stats["last_parse_at"] = time.time()
        self._stats.pop("last_failure_stage", None)
        self._stats["scan_state"] = "empty" if not ads else "parsed"
        self.dlog(f"scrape parsed: {len(trades)} trade(s) with real requests"
                  + (f", {stats['tag_only']} tag-only ad(s) skipped"
                     if stats.get("tag_only") else ""))
        self.dlog(f"found {len(trades)} trade ad(s)")
        return trades

    def _handle_trade(self, trade, ctx, skips=None):
        """skips: optional Counter - the skip reason is counted so run() can
        log a per-scan breakdown (debug keeps the per-trade detail lines)."""
        def _skip(reason):
            if skips is not None:
                skips[reason] += 1
            return False

        if self._stop_event.is_set():
            return _skip("stopped")
        signature = get_trade_signature(trade)
        uncertain_key = (str(ctx.get("bot_channel")), signature)
        if uncertain_key in self._uncertain_alerts:
            return _skip("delivery unknown")
        if signature in self.processed_ads or (
            trade.get("source") == "routility" and trade["id"] in self._routility_seen
        ):
            self.dlog(f"trade {trade['id']} by {trade['player_name']}: "
                      f"skip (already processed)")
            return _skip("already seen")
        original = trade
        basis = ctx.get("alert_value_basis", ad_valuation.DEFAULT_BASIS)
        prices = ctx.get("prices", {})
        rate = ctx.get("usd_per_1000_robux")
        item_mode = ctx.get("item_filters") is not None
        cash = ad_valuation.has_cash(original)
        if item_mode and cash:
            ranges = list(_applicable_item_ranges(original, ctx))
            if reason := _item_range_error(original, ctx, ranges=ranges):
                return _skip(reason)
            range_bases = {bounds[0] for bounds, _ in ranges}
            if len(range_bases) == 1:
                basis = next(iter(range_bases))
            elif not rate and ad_valuation.USD_BASIS in range_bases:
                # Cash totals can still be expressed in dollars without a rate.
                basis = ad_valuation.USD_BASIS
        if not rate and ad_valuation.needs_robux_rate(original, basis):
            return _skip("missing USD per 1,000 Robux")
        if cash or basis != ad_valuation.DEFAULT_BASIS:
            trade = ad_valuation.price_trade(original, basis, prices, rate)
            if trade is None:
                return _skip("missing item valuation")
        normal_match = should_alert_trade(trade, ctx["inventory"], ctx["wanted"],
                                  ctx["require_all"], ctx["avoid_projected"],
                                  ctx.get("filters"),
                                  ctx.get("include_requesting_adds", True),
                                  ctx.get("max_side_ratio", 0))
        range_error = _item_range_error(original, ctx) if item_mode and normal_match and not cash else None
        normal_match = normal_match and not range_error
        alternatives = [] if normal_match else matching_request_alternatives(
            trade, ctx['inventory'], ctx['wanted'], ctx['require_all'], ctx['avoid_projected'],
            ctx.get('filters'), ctx.get('include_requesting_adds', True), ctx.get('max_side_ratio', 0),
            enabled=ctx.get('request_alternatives_enabled', False),
            tolerance_pct=ctx.get('request_alternatives_tolerance_pct', 10))
        if item_mode and alternatives:
            alternatives = [str(item["id"]) for item in original["request_items"]
                            if str(item["id"]) in alternatives and not _item_range_error(
                                dict(original, request_items=[item], request_value=item["value"]), ctx)]
        if not normal_match and not alternatives:
            self.dlog(f"trade {trade['id']} by {trade['player_name']}: "
                      f"skip (filters: offer_value={trade['offer_value']} "
                      f"request_value={trade['request_value']})")
            return _skip(range_error or "filtered")
        analysis = analyze_trade(trade, float("-inf"))
        if analysis is None:
            self.dlog(f"trade {trade['id']} by {trade['player_name']}: "
                      f"skip (analysis failed)")
            return _skip("analysis error")
        value_note = (f"{len(alternatives)} qualified alternative(s); original full-ad value change "
                      f"{analysis['profit_percentage']:+.1f}%" if alternatives
                      else f"+{analysis['profit_percentage']:.1f}%")
        if not (ctx.get("bot_token") and ctx.get("bot_channel")):
            self.log(f"no Discord destination - match from {trade['player_name']} "
                     f"({value_note})")
            return _skip("no bot credentials")
        destination = (hashlib.sha256(str(ctx["bot_token"]).encode()).hexdigest(),
                       str(ctx["bot_channel"]))
        if destination in self._blocked_notifications:
            return _skip("notifications unavailable")
        if self._hold_blocked(trade, ctx):
            return _skip("on hold")
        self.dlog(f"trade {trade['id']} by {trade['player_name']}: posting "
                  f"alert ({value_note})")
        # Ping only the bucket this match belongs to: wanted-offer alerts use
        # ping_wanted, everything else ping_generic. Off = silent card.
        wanted_match = not alternatives and any(
            not i["is_tag"] and str(i["id"]) in ctx["wanted"]
            for i in trade["offer_items"])
        ping = ctx["user_id"] if ctx[
            "ping_wanted" if wanted_match else "ping_generic"] else ""
        display = ctx.get("display_value_basis", ad_valuation.DEFAULT_BASIS)
        shown = (trade if display == basis else
                 original if display == ad_valuation.DEFAULT_BASIS and not cash else
                 ad_valuation.price_trade(original, display, prices, rate))
        if basis != ad_valuation.DEFAULT_BASIS or display != ad_valuation.DEFAULT_BASIS:
            trade = dict(trade, pricing={
                "display_source": "USD" if display == ad_valuation.USD_BASIS else "Value",
                "display_unit": "usd" if display == ad_valuation.USD_BASIS else "value",
                "offer_display_value": shown["offer_value"] if shown else None,
                "request_display_value": shown["request_value"] if shown else None,
                "usd_available": basis == ad_valuation.USD_BASIS,
                "offer_usd": trade["offer_value"] if basis == ad_valuation.USD_BASIS else None,
                "request_usd": trade["request_value"] if basis == ad_valuation.USD_BASIS else None,
            })
        try:
            delivered = send_trade_alert("", ping, trade, analysis,
                                         ctx["inventory"], ctx["wanted"],
                                         ctx["require_all"], ctx["min_profit"],
                                         ctx["avoid_projected"],
                                         ctx.get("bot_token"),
                                         ctx.get("bot_channel"),
                                         service=self, alternative_ids=alternatives or None)
        except Exception as e:
            from core import discord_bot
            if getattr(e, "outcome", None) == "unknown" or isinstance(
                    e, (requests.Timeout, requests.ConnectionError)):
                self._uncertain_alerts.add(uncertain_key)
                self.log("Alert delivery unknown; not retried this run. Check the channel "
                         "before restarting: restart does not prove delivery failed.")
            elif isinstance(e, discord_bot.Rejected) and e.status != 429:
                self._blocked_notifications.add(destination)
            self._stats["errors"] = self._stats.get("errors", 0) + 1
            self.log(f"alert send FAILED for {trade['player_name']} "
                     f"({value_note}): {e}")
            return _skip("send failed")
        if not delivered:
            if self._stop_event.is_set():
                self.log(f"alert send stopped for {trade['player_name']}")
                return _skip("stopped")
            self.log(f"alert send skipped for {trade['player_name']} "
                     f"(missing Discord destination)")
            return _skip("send skipped")
        self.log(f"alerted {trade['player_name']} ({value_note})")
        self._remember(signature)
        if trade.get("source") == "routility":
            self._save_routility_seen(trade["id"])
        return True

    def _build_ctx(self, cfg, shared):
        from core import config as core_config
        app = shared.get("app", {}) if isinstance(shared, dict) else {}
        enabled = cfg.get('request_alternatives_enabled', False)
        tolerance = cfg.get('request_alternatives_tolerance_pct', 10.0)
        try:
            valid = type(enabled) is bool and type(tolerance) in (int, float) and math.isfinite(tolerance) and tolerance >= 0
        except OverflowError:
            valid = False
        if not valid:
            self.log('invalid requested-item alternatives settings; fallback disabled')
            enabled, tolerance = False, 10.0
        basis = cfg.get("alert_value_basis", ad_valuation.DEFAULT_BASIS)
        display = cfg.get("display_value_basis", ad_valuation.DEFAULT_BASIS)
        if basis not in tuple(ad_valuation.BASIS_LABELS):
            basis = ad_valuation.DEFAULT_BASIS
        if display not in tuple(ad_valuation.BASIS_LABELS):
            display = ad_valuation.DEFAULT_BASIS
        by_basis = cfg.get("value_filters_by_basis")
        filters = (cfg.get("value_filters") if basis == ad_valuation.DEFAULT_BASIS else
                   by_basis.get(basis) if isinstance(by_basis, dict) else {})
        item_filters = ad_valuation.item_filters(cfg)
        if item_filters is not None:
            basis, filters = ad_valuation.DEFAULT_BASIS, {}
            item_filters = {str(item_id): (bounds["basis"], *_filters_normalize(
                {str(item_id): bounds}).get(str(item_id), (None, None)))
                for item_id, bounds in item_filters.items()
                if isinstance(bounds, dict) and bounds.get("basis") in tuple(ad_valuation.BASIS_LABELS)}
        token, channel = discord_connect.resolve(
            "trade_alerts", app.get("bot_token") or "", cfg.get("channel_id") or "")
        return {"user_id": core_config.shared_mention(shared, "trade_alerts"),
                "ping_wanted": bool(app.get("ping_wanted", True)),
                "ping_generic": bool(app.get("ping_generic", True)),
                "min_profit": float("-inf"),  # legacy send signature; no profit gate
                "avoid_projected": bool(cfg.get("avoid_projected_offers", True)),
                "require_all": bool(cfg.get("require_all_requested", False)),
                "request_alternatives_enabled": enabled,
                "request_alternatives_tolerance_pct": tolerance,
                "include_requesting_adds": bool(cfg.get("include_requesting_adds", True)),
                "max_side_ratio": (float(cfg.get("max_side_ratio") or 0)
                                   if cfg.get("max_side_ratio_enabled", True) else 0),
                "hold_scope": cfg.get("hold_scope", "off"),
                "bot_token": token, "bot_channel": channel,
                "inventory": Counter(str(i) for i in cfg.get("inventory_ids", []) or []),
                "wanted": {str(i) for i in cfg.get("wanted_ids", []) or []},
                "alert_value_basis": basis,
                "item_filters": item_filters,
                "display_value_basis": display,
                "usd_per_1000_robux": ad_valuation.amount(cfg.get("usd_per_1000_robux")),
                "filters": _filters_normalize(filters)}

    def run(self):
        self._uncertain_alerts.clear()
        self._blocked_notifications.clear()
        cfg = self._cfg()
        self._load_routility_seen()
        from core import config as core_config
        shared = core_config.ensure_ready()
        self._debug_cfg = shared
        ctx = self._build_ctx(cfg, shared)
        self.log(f"inventory: {len(ctx['inventory'])} item(s), "
                  f"wanted: {len(ctx['wanted'])} item(s)"
                 + (f", range filters: {len(ctx['filters'])}"
                    if ctx["filters"] else ""))
        if not (ctx["bot_token"] and ctx["bot_channel"]):
            self.log("no Discord destination - matches will only be logged")
        self._stats.update({"scans": 0, "alerts": 0, "errors": 0,
                            "scrape_errors": 0})
        for k in ("scan_state", "last_http_status", "retry_after",
                  "last_fetch_at", "last_parse_at", "last_failure_stage",
                  "malformed", "next_scan_at"):
            self._stats.pop(k, None)
        while not self._stop_event.is_set():
            try:
                # settings truly apply live: rebuild the whole context every
                # scan (threshold, filters, lists, bot config) — no restart needed
                shared = core_config.ensure_ready()
                self._debug_cfg = shared
                cfg = self._cfg()
                ctx = self._build_ctx(cfg, shared)
                self._stats["scans"] += 1
                self._stats["activity"] = "Scanning"
                self.dlog(f"scan #{self._stats['scans']}: "
                          f"inventory={len(ctx['inventory'])} wanted={len(ctx['wanted'])}")
                found = 0
                skips = Counter()
                trades, provider_status = self._scan_feeds(cfg)
                if trades and (ctx["alert_value_basis"] != ad_valuation.DEFAULT_BASIS or
                               ctx["display_value_basis"] != ad_valuation.DEFAULT_BASIS or
                               any(basis != ad_valuation.DEFAULT_BASIS
                                   for basis, _, _ in (ctx["item_filters"] or {}).values())):
                    from core.routility_aliases import get_prices
                    ctx["prices"] = get_prices()
                self._prune_pending(trades)
                for trade in trades:
                    if self._stop_event.is_set():
                        break
                    if self._handle_trade(trade, ctx, skips):
                        found += 1
                        self._stats["alerts"] += 1
                if self._stop_event.is_set():
                    break
                if found:
                    self._stats["scan_state"] = "matches"
                elif self._stats.get("scan_state") == "parsed":
                    self._stats["scan_state"] = "no_match"
                # one summary line per scan carries the skip breakdown the
                # per-trade dlog lines used to hide behind debug mode
                msg = (f"scan complete - {found} new good deal(s)" if found else
                       ("scan complete - no trade ads"
                        if self._stats.get("scan_state") == "empty" else
                        "scan complete - no matching good deals"))
                if skips:
                    msg += " | skipped: " + ", ".join(
                        f"{label} x{n}" for label, n in skips.most_common())
                price_status = [f"{count} skipped ({reason})" for reason, count in skips.items()
                                if reason in ("missing item valuation", "missing USD per 1,000 Robux")]
                provider_status = " · ".join(filter(None, (provider_status, *price_status)))
                if found:
                    self.log(f"scan complete - {found} new match(es)")
                self.dlog(msg)
                self._stats["activity"] = provider_status
            except ScrapeError as e:
                self._stats["errors"] += 1
                self._stats["scrape_errors"] = \
                    self._stats.get("scrape_errors", 0) + 1
                self._stats["scan_state"] = "failed"
                self._stats["last_failure_stage"] = e.stage
                self._stats["activity"] = f"Scan failed: {e}"
                self.log(f"scan failed ({e.stage}): {e}")
            except Exception as e:
                self._stats["errors"] += 1
                self._stats["activity"] = "Scan failed"
                self.log_exception(f"scan failed: {e}")
            # Normal cadence remains intact; only an active server limit extends it.
            wait = (ALERT_INTERVAL if cfg.get("routility_enabled", False) else
                    max(ALERT_INTERVAL, rate_limits.remaining(("rolimons_web",))))
            self._stats["next_scan_at"] = time.time() + wait
            try:
                self.sleep(wait)
            finally:
                self._stats.pop("next_scan_at", None)
