r"""Trade Alerts service: Rolimons trade scrape -> filtered Discord alerts.

Port of Rolimons Trade Alerter/rolimon_bot.py as a service thread. The only
behavior change is list input: inventory/wanted come from config id sets
(inventory_ids / wanted_ids, picked by clicking in the UI) instead of
my_inventory.txt / wanted_items.txt. Name helpers stay for catalog search
and the one-time txt -> id migration.
"""
import io
import json
import math
import re
import time
from collections import Counter
from datetime import datetime

import requests

from services.base import BaseService

TRADES_URL = "https://www.rolimons.com/trades"
ALERT_INTERVAL = 30
# Cloudflare 403s the bare two-header request this used to send. It gates the
# HTML page (the JSON API is open), so the page fetch needs a real browser
# fingerprint - curl_cffi impersonation, same as adurite_api.
IMPERSONATE = "chrome120"
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
               "image/avif,image/webp,*/*;q=0.8"),
    "Accept-Language": "en-US,en;q=0.9",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Connection": "keep-alive",
}
_tag_memo = {}
def _tag_img(name):
    """Real Rolimons tag tile (tradetag{name}-420.png), memoized."""
    if name in _tag_memo:
        return _tag_memo[name]
    try:
        from PIL import Image
        url = f"https://www.rolimons.com/images/tradetag{name.lower()}-420.png"
        r = requests.get(url, timeout=8)
        im = Image.open(io.BytesIO(r.content)) if r.ok else None
        if im:
            im.load()
            im = im.convert("RGBA")
    except Exception:
        im = None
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


def extract_js_variable(html, variable_name):
    """Extract a JS array/object variable; tolerates trailing commas."""
    try:
        pattern = rf"var {variable_name}\s*=\s*(\[.*?\]|\{{.*?\}});"
        match = re.search(pattern, html, re.DOTALL)
        if match:
            cleaned = re.sub(r",\s*([}\]])", r"\1", match.group(1))
            return json.loads(cleaned)
    except Exception as e:
        from core import debug as _debug
        _debug.dlog("alerts", f"extract_js_variable({variable_name}) parse failed: {e}")
        return None
    return None


def _item_entry(item_id, item_details):
    if item_id in SPECIAL_TAGS:
        name = SPECIAL_TAGS.get(item_id, f"Tag_{item_id}")
        return {"name": name, "value": 0, "rap": 0, "id": item_id,
                "is_tag": True, "is_projected": False}
    info = item_details.get(str(item_id), [])
    if len(info) < 4:
        return None
    return {"name": info[0], "value": info[3] if (info[3] or 0) > 0 else info[2] or 0,
            "rap": info[2] or 0, "id": item_id, "is_tag": False,
            "is_projected": len(info) > 7 and info[7] == 1}


def process_trade_ads(trade_ads, item_details, stats=None):
    """Raw Rolimons JS arrays -> trade dicts with real requested items only.

    stats: optional dict receiving {"malformed": n} - the count of ads that
    threw during parsing, so a Rolimons schema change is visible instead of
    a silent empty list."""
    processed = []
    malformed = 0
    for ad_data in trade_ads or []:
        try:
            if len(ad_data) < 6:
                malformed += 1
                continue
            offer_items, offer_value, offer_rap = [], 0, 0
            offer_data, request_data = ad_data[4], ad_data[5]
            if offer_data and "items" in offer_data:
                for item_id in offer_data["items"][:4]:
                    entry = _item_entry(item_id, item_details or {})
                    if entry:
                        offer_items.append(entry)
                        offer_value += entry["value"]
                        offer_rap += entry["rap"]
            request_items, request_value, request_rap, request_tags = [], 0, 0, []
            if request_data:
                if "items" in request_data:
                    for item_id in request_data["items"][:4]:
                        entry = _item_entry(item_id, item_details or {})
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
                     "request_items": request_items, "request_value": request_value,
                     "request_rap": request_rap, "request_tags": request_tags,
                     "requesting_adds": ("Adds" in request_tags or any(
                         i["is_tag"] and i["id"] == 10 for i in request_items)),
                     "scraped_at": datetime.now().isoformat()}
            if any(not item["is_tag"] for item in request_items):
                processed.append(trade)
            elif stats is not None:
                stats["tag_only"] = stats.get("tag_only", 0) + 1
        except Exception:
            malformed += 1
            continue
    if stats is not None:
        stats["malformed"] = malformed
    return processed


def get_trade_signature(trade):
    return (str(trade["player_id"]),
            tuple(sorted(item["id"] for item in trade["offer_items"])),
            tuple(sorted(item["id"] for item in trade["request_items"])),
            trade.get("offer_robux", 0) or 0)


def analyze_trade(trade, min_profit_percent):
    try:
        value_difference = trade["offer_value"] - trade["request_value"]
        rap_difference = trade["offer_rap"] - trade["request_rap"]
        robux_value = (trade["offer_robux"] or 0) * 0.7 if trade["offer_robux"] else 0
        value_difference += robux_value
        if trade["request_value"] > 0:
            profit_percentage = (value_difference / trade["request_value"]) * 100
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
    """inventory = set of id strings (trade item ids are Rolimons ids)."""
    owned = [item for item in trade["request_items"] if not item["is_tag"]
             and str(item["id"]) in inventory]
    if require_all:
        real = [item for item in trade["request_items"] if not item["is_tag"]]
        return bool(inventory) and len(owned) == len(real) and bool(real)
    return bool(owned)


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
    present = (offer_ids | request_ids) & set(filters) & (inventory | wanted)
    if len(present) != 1:
        return True
    fid = next(iter(present))
    lo, hi = filters[fid]
    totals = []
    if fid in offer_ids and fid in wanted:
        totals.append(trade["request_value"])
    if fid in request_ids and fid in inventory:
        totals.append(trade["offer_value"])
    return all((lo is None or t >= lo) and (hi is None or t <= hi)
               for t in totals)


def _side_ratio_ok(trade, inventory, wanted, max_side_ratio):
    # adds cap: checked side total can't exceed N% of the matched item(s)
    if not max_side_ratio or max_side_ratio <= 0:
        return True
    wv = sum(i["value"] for i in trade["offer_items"]
             if not i["is_tag"] and str(i["id"]) in wanted)
    iv = sum(i["value"] for i in trade["request_items"]
             if not i["is_tag"] and str(i["id"]) in inventory)
    return not ((wv and trade["request_value"] > wv * max_side_ratio / 100) or
                (iv and trade["offer_value"] > iv * max_side_ratio / 100))


def should_alert_trade(trade, inventory, wanted, require_all, avoid_projected,
                       filters=None, include_requesting_adds=True,
                       max_side_ratio=0):
    if not include_requesting_adds and trade.get("requesting_adds"):
        return False
    if avoid_projected and any(item.get("is_projected") for item in trade["offer_items"]):
        return False
    if not inventory and not wanted:
        return True
    if not (_inventory_match(trade, inventory, require_all) or any(
            not item["is_tag"] and str(item["id"]) in wanted
            for item in trade["offer_items"])):
        return False
    return (_range_ok(trade, inventory, wanted, filters)
            and _side_ratio_ok(trade, inventory, wanted, max_side_ratio))


def create_discord_embed(trade, analysis, inventory, wanted, require_all,
                         min_profit_percent, avoid_projected):
    value_diff = analysis["value_difference"]
    rap_diff = analysis["rap_difference"]
    profit_str = f"+{analysis['profit_percentage']:.1f}%"
    main_item = next((i["name"] for i in trade["offer_items"] if not i["is_tag"]),
                     trade["offer_items"][0]["name"] if trade["offer_items"] else "No items")
    main_item_id = next((i["id"] for i in trade["offer_items"] if not i["is_tag"]),
                        None)
    inventory_match = bool(inventory) and _inventory_match(trade, inventory, require_all)
    wanted_match = bool(wanted) and any(
        not i["is_tag"] and str(i["id"]) in wanted for i in trade["offer_items"])
    if inventory_match and wanted_match:
        title = f"🎯💰 Good Deal {profit_str} with {main_item} by {trade['player_name']}"
    elif inventory_match:
        title = f"💰 Good Deal {profit_str} with {main_item} by {trade['player_name']}"
    elif wanted_match:
        title = f"🎯 Good Deal {profit_str} with {main_item} by {trade['player_name']}"
    else:
        title = f"Good Deal {profit_str} with {main_item} by {trade['player_name']}"
    offered = ""
    for item in trade["offer_items"][:4]:
        if item["is_tag"]:
            offered += f"{item['name']}\n"
        else:
            prefix = ("\U0001f3af " if str(item["id"]) in wanted
                      else "\u26a0\ufe0f " if item.get("is_projected") else "")
            offered += f"{prefix}{item['name']} ({format_value(item['value'])})\n"
    if trade["offer_robux"]:
        offered += f"Robux ({format_value(int(trade['offer_robux'] * 0.7))} after tax)\n"
    requested = ""
    for item in trade["request_items"][:4]:
        if item["is_tag"]:
            requested += f"{item['name']}\n"
        else:
            mark = "\u2705 " if str(item["id"]) in inventory else ""
            requested += f"{mark}{item['name']} ({format_value(item['value'])})\n"
    if trade["request_tags"]:
        requested += f"\nTags: {', '.join(trade['request_tags'])}"
    projected = any(item.get("is_projected") for item in trade["offer_items"])
    fields = [
        {"name": "Item", "value": main_item, "inline": True},
        {"name": "Value Difference",
         "value": f"+{format_value(value_diff)}" if value_diff >= 0 else format_value(value_diff),
         "inline": True},
        {"name": "RAP Difference",
         "value": f"+{format_value(rap_diff)}" if rap_diff >= 0 else format_value(rap_diff),
         "inline": True},
        {"name": "Profit %", "value": profit_str, "inline": True},
        {"name": "Offered", "value": offered or "Nothing", "inline": True},
        {"name": "Requested", "value": requested or "Nothing", "inline": True},
        {"name": "Match Type",
         "value": " | ".join(([("✅ Inventory Match" if inventory_match else "")] +
                              [("🎯 Wanted Item Offered" if wanted_match else "")] +
                              [("📋 No Filters (showing all)" if not inventory_match and not wanted_match and not inventory and not wanted else "")]) or ["None"]),
         "inline": False},
        {"name": "Trade* Total Value",
         "value": (f"Offered: {format_value(trade['offer_value'] + (trade['offer_robux'] * 0.7 if trade['offer_robux'] else 0))}\n"
                   f"Requested: {format_value(trade['request_value'])}"),
         "inline": False},
    ]
    if trade["request_tags"]:
        fields.append({"name": "Tags", "value": ", ".join(trade["request_tags"]),
                       "inline": False})
    if projected and not avoid_projected:
        fields.append({"name": "⚠️ Warning",
                       "value": "This trade contains projected items in the offer (value may drop)",
                       "inline": False})
    thumbnail = "https://www.rolimons.com/favicon.ico"
    if main_item_id:
        try:
            from core import thumbs as _thumbs
            thumbs = _thumbs.fetch_thumbnails([main_item_id])
            if thumbs:
                thumbnail = thumbs[str(main_item_id)]
        except Exception:
            pass
    return {"title": title, "color": 16753920 if projected and not avoid_projected else 65280,
            "fields": fields,
            "footer": {"text": f"Rolimon Trade Bot • min +{min_profit_percent}% • {datetime.now():%Y-%m-%d %H:%M:%S}"},
            "thumbnail": {"url": thumbnail}}


def _img_for(item_id):
    try:
        from PIL import Image
        from core import thumbs as _thumbs, imgcache as _img
        url = _thumbs.fetch_thumbnails([item_id]).get(str(item_id))
        path = _img.get(url) if url else None
        if path:
            im = Image.open(path); im.load()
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


def render_trade_card(trade, wanted=(), inventory=(), totals=True,
                      header=True, badge="", match=""):
    """Rolimons trade-ad card -> PNG bytes (mirrors rolimons.com/trades)."""
    from PIL import Image, ImageDraw, ImageFont
    try:
        fb = ImageFont.truetype("segoeuib.ttf", 16)
        fl = ImageFont.truetype("segoeui.ttf", 12)
        fs = ImageFont.truetype("segoeui.ttf", 11)
        fg = ImageFont.truetype("segoeuib.ttf", 14)
    except OSError:
        fb = fl = fs = fg = ImageFont.load_default()
    cell, gap, pad = 120, 10, 18
    n = max(4, len(trade["offer_items"]) + (1 if trade.get("offer_robux") else 0))
    n2 = max(4, len(trade["request_items"]))
    col_w = n * cell + (n - 1) * gap
    col_w2 = n2 * cell + (n2 - 1) * gap
    hh = 46 if header else 0
    tot_h = 44 if totals else 10
    W = pad * 2 + col_w + col_w2 + 40
    H = pad + hh + 30 + cell + tot_h + pad
    im = Image.new("RGB", (W, H), (28, 30, 38))
    d = ImageDraw.Draw(im)
    if header:
        av = _avatar_for(trade.get("player_id"))
        if av:
            av = av.resize((38, 38))
            im.paste(av, (pad, pad), av)
        d.text((pad + 48, pad + 2), str(trade["player_name"]),
               font=fb, fill=(240, 240, 245))
        if match:
            d.text((pad + 48, pad + 24), match, font=fs, fill=(145, 148, 158))
    if badge:
        bw = d.textlength(badge, font=fb)
        d.text((W - pad - bw, pad + 10), badge, font=fb, fill=(88, 205, 105))

    def _side(items, x0, heading, value, rap, match_ids=(), mark=None, totals=True,
              cw=None):
        cw = cw or col_w
        d.text((x0 + (cw - d.textlength(heading, font=fb)) / 2, pad + hh + 4),
               heading, font=fb, fill=(232, 234, 240))
        shown = items
        for i in range(max(4, len(shown))):
            x, y = x0 + i * (cell + gap), pad + hh + 34
            d.rounded_rectangle([x, y, x + cell, y + cell], radius=10, fill=(38, 41, 51))
            if i >= len(shown):
                continue
            it = shown[i]
            if it["is_tag"]:
                pic = _tag_img(str(it["name"]))
                robux = it.get("robux_amt")
                if pic:
                    if robux:
                        pic.thumbnail((cell - 6, cell - 34))
                        im.paste(pic, (x + (cell - pic.width) // 2,
                                       y + 8), pic)
                    else:
                        pic.thumbnail((cell - 6, cell - 6))
                        im.paste(pic, (x + (cell - pic.width) // 2,
                                       y + (cell - pic.height) // 2), pic)
                else:
                    d.text((x + 8, y + cell // 2 - 6), str(it["name"])[:12],
                           font=fl, fill=(185, 189, 200))
                if robux:
                    amt = f"R$ {robux:,}"
                    tw = d.textlength(amt, font=fs)
                    d.text((x + (cell - tw) / 2, y + cell - 26), amt,
                           font=fs, fill=(88, 205, 105))
                continue
            pic = _img_for(it["id"])
            if pic:
                pic.thumbnail((cell - 12, cell - 12))
                im.paste(pic, (x + (cell - pic.width) // 2,
                               y + (cell - pic.height) // 2), pic)
            else:
                d.text((x + 8, y + cell // 2 - 6), str(it["name"])[:12],
                       font=fl, fill=(185, 189, 200))
            if mark and not it["is_tag"] and str(it["id"]) in match_ids:
                col = (255, 190, 60) if mark == "\u2605" else (88, 205, 105)
                d.ellipse([x + cell - 26, y + 6, x + cell - 6, y + 26], fill=(18, 19, 25))
                d.text((x + cell - 21, y + 6), mark, font=fg, fill=col)
        if totals:
            for j, (lab, num) in enumerate(
                    [("Value", f"{value:,}"), ("RAP", f"{rap:,}")]):
                lw = d.textlength(lab + " ", font=fl)
                nw = d.textlength(num, font=fg)
                lx = x0 + (cw - lw - nw) / 2
                ly = y + cell + 12 + j * 18
                d.text((lx, ly), lab + " ", font=fl, fill=(150, 153, 164))
                d.text((lx + lw, ly), num, font=fg, fill=(88, 205, 105))

    _side(trade["offer_items"], pad, "Offering",
          trade["offer_value"], trade["offer_rap"], wanted, "*")
    have_tags = {i["name"] for i in trade["request_items"] if i["is_tag"]}
    req_cells = trade["request_items"] + [
        {"name": t, "id": 0, "is_tag": True, "is_projected": False,
         "value": 0, "rap": 0} for t in trade.get("request_tags", [])
        if t not in have_tags]
    _side(req_cells, pad + col_w + 40, "Requesting",
          trade["request_value"], trade["request_rap"], inventory, "+")
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()




def _cv2_gallery(items, thumbs):
    """Media-gallery row of item thumbnails (max 10); None when empty."""
    imgs = [{"media": {"url": thumbs[str(i["id"])]}}
            for i in items if not i["is_tag"] and thumbs.get(str(i["id"]))]
    return {"type": 12, "items": imgs[:10]} if imgs else None


def _cv2_trade(trade, analysis, inventory, wanted, min_profit, avoid_projected,
               user_id, card_name=None):
    """Whole-card Components V2 message: avatar/name section, Offering and
    Requesting thumbnail galleries (the cells), totals, action buttons."""
    import urllib.parse
    thumbs = {}
    ids = [i["id"] for i in trade["offer_items"] + trade["request_items"]
           if not i["is_tag"]]
    try:
        from core import thumbs as _thumbs
        thumbs = _thumbs.fetch_thumbnails(ids)
    except Exception:
        pass
    avatar = ""
    try:
        r = requests.get("https://thumbnails.roblox.com/v1/users/avatar-headshot",
                         params={"userIds": trade["player_id"], "size": "48x48",
                                 "format": "Png", "isCircular": "false"},
                         timeout=8)
        avatar = (r.json().get("data") or [{}])[0].get("imageUrl") or ""
    except Exception:
        pass
    projected = any(i.get("is_projected") for i in trade["offer_items"])
    profit = analysis["profit_percentage"]
    ping = f"<@{user_id}> " if user_id else ""
    inv_m = _inventory_match(trade, inventory, False)
    wan_m = any(not i["is_tag"] and str(i["id"]) in wanted
                for i in trade["offer_items"])
    match = " ".join(x for x in
                     ["Inventory" if inv_m else "", "Wanted" if wan_m else ""]
                     if x) or "Deal"
    inner = ([{"type": 10, "content": ping.rstrip()}]
                if ping else [])
    if card_name:
        inner.append({"type": 12, "items": [{"media": {"url": "attachment://" + card_name}}]})
    if not card_name:
        inner += [{"type": 10, "content": "### Offering"}]
        g = _cv2_gallery(trade["offer_items"], thumbs)
        inner.append(g or {"type": 10, "content": "-# (no item images)"})
    robux = (f" + Robux {format_value(int(trade['offer_robux'] * 0.7))} after tax"
             if trade.get("offer_robux") else "")
    tags = f" - Tags: {', '.join(trade['request_tags'])}" if trade["request_tags"] else ""
    if not card_name:
        inner += [{"type": 10, "content":
            f"-# Value {trade['offer_value']:,} - RAP {trade['offer_rap']:,}{robux}"},
                  {"type": 10, "content":
            f"-# Value {trade['request_value']:,} - RAP {trade['request_rap']:,}{tags}"}]
    inner += [{"type": 10, "content":
        (ping + f"Profit: **{profit:+.1f}%**  -  diff: "
         f"**{analysis["value_difference"]:+,.0f}** value / "
         f"**{analysis["rap_difference"]:+,.0f}** rap"
         + (" - contains projected" if projected and not avoid_projected else ""))}]
    buttons = [
        {"type": 2, "style": 5, "label": "Rolimons Profile",
         "url": f"https://www.rolimons.com/player/{trade['player_id']}"},
        {"type": 2, "style": 5, "label": "Send Trade",
         "url": f"https://www.roblox.com/users/{trade['player_id']}/trade"}]
    main = next((i for i in trade["offer_items"] if not i["is_tag"]), None)
    if main and wanted and str(main["id"]) in wanted:
        buttons.append({"type": 2, "style": 5,
                        "label": f"Mute {str(main['name'])[:20]}",
                        "url": (f"http://127.0.0.1:5100/api/alerts/mute"
                                f"?item_id={main['id']}&name="
                                f"{urllib.parse.quote(str(main['name']))}")})
    inner.append({"type": 1, "components": buttons})
    return {"flags": 32768,
            "allowed_mentions": {"users": [user_id] if user_id else []},
            "components": [{"type": 17, "accent_color":
                            16753920 if projected and not avoid_projected else 3066993,
                            "components": inner}]}


def send_trade_alert(webhook_url, discord_user_id, trade, analysis, inventory, wanted,
                     require_all, min_profit_percent, avoid_projected,
                     bot_token="", bot_channel=""):
    import urllib.parse
    embed = create_discord_embed(trade, analysis, inventory, wanted, require_all,
                                 min_profit_percent, avoid_projected)
    embed["author"] = {"name": str(trade["player_name"]),
                       "url": f"https://www.rolimons.com/player/{trade['player_id']}"}
    embed["url"] = f"https://www.rolimons.com/player/{trade['player_id']}"
    # Discord strips button components on channel webhooks -> links in embed.
    embed["description"] = (f"[Rolimons Profile](https://www.rolimons.com/player/{trade['player_id']})"
                            f" - [Send Trade](https://www.roblox.com/users/{trade['player_id']}/trade)")
    main = next((i for i in trade["offer_items"] if not i["is_tag"]), None)
    if main and wanted and str(main["id"]) in wanted:
        mute = (f"http://127.0.0.1:5100/api/alerts/mute"
                f"?item_id={main['id']}&name={urllib.parse.quote(str(main['name']))}")
        embed["description"] += f" - [Mute {str(main['name'])[:24]}]({mute})"
        payload["components"][0]["components"].append(
            {"type": 2, "style": 5, "label": f"Mute {str(main['name'])[:20]}",
             "url": mute})
    payload = {"content": f"<@{discord_user_id}>" if discord_user_id else "",
               "embeds": [embed],
               # channel webhooks strip components; the bot path renders them
               "components": [{"type": 1, "components": [
                   {"type": 2, "style": 5, "label": "Send Trade",
                    "url": f"https://www.roblox.com/users/{trade['player_id']}/trade"},
                   {"type": 2, "style": 5, "label": "Rolimons Profile",
                    "url": f"https://www.rolimons.com/player/{trade['player_id']}"}]}],
               "username": "Rolimon Trade Alerts",
               "avatar_url": "https://www.rolimons.com/favicon.ico"}
    files = None
    try:
        inv_m = _inventory_match(trade, inventory, require_all)
        wan_m = any(not i["is_tag"] and str(i["id"]) in wanted
                    for i in trade["offer_items"])
        _match = " ".join(x for x in ["Inventory" if inv_m else "",
                                      "Wanted" if wan_m else ""] if x)
        png = render_trade_card(
            trade, wanted, inventory,
            match=_match)
        if png:
            embed["image"] = {"url": "attachment://trade.png"}
            embed["fields"] = [f for f in embed["fields"]
                               if f["name"] not in ("Item", "Offered",
                                                    "Requested", "Trade* Total Value")]
            files = {"files[0]": ("trade.png", png, "image/png")}
    except Exception:
        files = None

    cv2_payload = None
    if bot_channel and bot_token:
        try:
            cv2_payload = _cv2_trade(trade, analysis, inventory, wanted,
                                     min_profit_percent, avoid_projected,
                                     discord_user_id,
                                     "trade.png" if files else None)
        except Exception:
            cv2_payload = None
    from core import discord_bot
    def _post():
        if bot_channel:
            ok, status, _ = discord_bot.post(bot_token, bot_channel,
                                             cv2_payload or payload, files)
            class _R:  # keep the existing retry/raise flow shape
                status_code = status
                def raise_for_status(self):
                    if not ok:
                        raise requests.HTTPError(f"discord {status}")
            return _R()
        if files:
            return requests.post(webhook_url, data={"payload_json": json.dumps(payload)},
                                 files=files, timeout=15)
        return requests.post(webhook_url, json=payload, timeout=10)

    response = _post()
    if response.status_code == 429:
        try:
            wait = float(response.json().get("retry_after", 1.0))
        except (ValueError, TypeError, AttributeError):
            wait = 2.0  # non-JSON 429 (Cloudflare fronting Discord): fixed backoff
        time.sleep(min(wait, 30))
        response = _post()
    response.raise_for_status()
    return True


class TradeAlertsService(BaseService):
    NAME = "alerts"

    def __init__(self):
        super().__init__()
        self.processed_ads = set()
        self._session = None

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
        """curl_cffi session when available, plain requests as a fallback."""
        if self._session is None:
            try:
                from curl_cffi import requests as cf
                self._session = cf.Session(impersonate=IMPERSONATE)
            except Exception:
                self._session = requests.Session()
            self._session.headers.update(HEADERS)
        return self._session

    def scrape(self):
        response = self._http().get(TRADES_URL, timeout=15)
        self.dlog(f"scrape HTTP {response.status_code}, {len(response.text)} chars")
        if response.status_code == 403:
            self.log("Rolimons blocked the request (Cloudflare 403) - retrying next scan")
            return []
        response.raise_for_status()
        html = response.text
        ads = extract_js_variable(html, "trade_ads") or \
            extract_js_variable(html, "trade_ads_full")
        details = extract_js_variable(html, "item_details")
        self.dlog(f"scrape extracted: {len(ads) if ads else 0} ad(s), "
                  f"{len(details) if details else 0} item detail(s)")
        if not ads or not details:
            self.log("could not extract trades/item details from page")
            return []
        stats = {}
        trades = process_trade_ads(ads, details, stats)
        if stats.get("malformed"):
            self.log(f"warning: {stats['malformed']} ad(s) failed to parse "
                     f"- Rolimons may have changed the page schema")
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

        signature = get_trade_signature(trade)
        if signature in self.processed_ads:
            self.dlog(f"trade {trade['id']} by {trade['player_name']}: "
                      f"skip (already processed)")
            return _skip("already seen")
        if not should_alert_trade(trade, ctx["inventory"], ctx["wanted"],
                                  ctx["require_all"], ctx["avoid_projected"],
                                  ctx.get("filters"),
                                  ctx.get("include_requesting_adds", True),
                                  ctx.get("max_side_ratio", 0)):
            self.dlog(f"trade {trade['id']} by {trade['player_name']}: "
                      f"skip (filters: offer_value={trade['offer_value']} "
                      f"request_value={trade['request_value']})")
            return _skip("filtered")
        analysis = analyze_trade(trade, ctx["min_profit"])
        if analysis is None:
            self.dlog(f"trade {trade['id']} by {trade['player_name']}: "
                      f"skip (analysis failed)")
            return _skip("analysis error")
        if not analysis["is_good_deal"]:
            self.dlog(f"trade {trade['id']} by {trade['player_name']}: "
                      f"skip (profit {analysis['profit_percentage']:.1f}% < min {ctx['min_profit']}%)")
            return _skip("below min profit")
        if not ctx["webhook"]:
            self.log(f"no webhook - match from {trade['player_name']} "
                     f"(+{analysis['profit_percentage']:.1f}%)")
            self._remember(signature)
            return True
        self.dlog(f"trade {trade['id']} by {trade['player_name']}: posting "
                  f"webhook (+{analysis['profit_percentage']:.1f}%)")
        # Ping only the bucket this match belongs to: wanted-offer alerts use
        # ping_wanted, everything else ping_generic. Off = silent embed.
        wanted_match = any(
            not i["is_tag"] and str(i["id"]) in ctx["wanted"]
            for i in trade["offer_items"])
        ping = ctx["user_id"] if ctx[
            "ping_wanted" if wanted_match else "ping_generic"] else ""
        try:
            send_trade_alert(ctx["webhook"], ping, trade, analysis,
                             ctx["inventory"], ctx["wanted"], ctx["require_all"],
                             ctx["min_profit"], ctx["avoid_projected"],
                             ctx.get("bot_token"), ctx.get("bot_channel"))
        except Exception as e:
            # one dead webhook used to abort the whole scan batch (and the
            # trade stayed unprocessed, so it blocked every later ad each
            # scan). Log it, count it, keep going - retried next scan.
            self._stats["errors"] = self._stats.get("errors", 0) + 1
            self.log(f"alert send FAILED for {trade['player_name']} "
                     f"(+{analysis['profit_percentage']:.1f}%): {e}")
            return _skip("send failed")
        self.log(f"alerted {trade['player_name']} (+{analysis['profit_percentage']:.1f}%)")
        self._remember(signature)
        return True

    def _build_ctx(self, cfg, shared):
        from core import config as core_config
        app = shared.get("app", {}) if isinstance(shared, dict) else {}
        return {"webhook": core_config.shared_webhook(shared, "trade_alerts"),
                "user_id": core_config.shared_mention(shared, "trade_alerts"),
                "ping_wanted": bool(app.get("ping_wanted")),
                "ping_generic": bool(app.get("ping_generic")),
                "min_profit": float(cfg.get("min_profit_percent", 10)),
                "avoid_projected": bool(cfg.get("avoid_projected_offers", True)),
                "require_all": bool(cfg.get("require_all_requested", False)),
                "include_requesting_adds": bool(cfg.get("include_requesting_adds", True)),
                "max_side_ratio": float(cfg.get("max_side_ratio") or 0),
                "bot_token": shared.get("app", {}).get("bot_token") or "",
                "bot_channel": (cfg.get("channel_id")
                                or shared.get("app", {}).get("bot_channel_id") or ""),
                "inventory": {str(i) for i in cfg.get("inventory_ids", []) or []},
                "wanted": {str(i) for i in cfg.get("wanted_ids", []) or []},
                "filters": _filters_normalize(cfg.get("value_filters"))}

    def run(self):
        cfg = self._cfg()
        from core import config as core_config
        shared = core_config.ensure_ready()
        self._debug_cfg = shared
        ctx = self._build_ctx(cfg, shared)
        self.log(f"inventory: {len(ctx['inventory'])} item(s), "
                 f"wanted: {len(ctx['wanted'])} item(s), "
                 f"min profit: {ctx['min_profit']}%"
                 + (f", range filters: {len(ctx['filters'])}"
                    if ctx["filters"] else ""))
        if ctx["webhook"]:
            try:
                requests.post(ctx["webhook"], json={
                    "content": f"<@{ctx['user_id']}>" if ctx["user_id"] else "",
                    "embeds": [{"title": "🤖 Rolimon Trade Bot Started!",
                                "description": "I'll ping you for every good trade deal I find!",
                                "color": 65280}],
                    "username": "Rolimon Trade Alerts",
                    "avatar_url": "https://www.rolimons.com/favicon.ico"}, timeout=10)
            except Exception as e:
                self.log(f"startup message failed: {e}")
        else:
            self.log("no webhook_url - matches will only be logged")
        self._stats.update({"scans": 0, "alerts": 0, "errors": 0})
        while not self._stop_event.is_set():
            try:
                # settings truly apply live: rebuild the whole context every
                # scan (threshold, filters, lists, webhook) — no restart needed
                shared = core_config.ensure_ready()
                self._debug_cfg = shared
                ctx = self._build_ctx(self._cfg(), shared)
                self._stats["scans"] += 1
                self._stats["activity"] = (f"Scanning Rolimons trades "
                                           f"(scan #{self._stats['scans']})")
                self.dlog(f"scan #{self._stats['scans']}: min_profit={ctx['min_profit']}% "
                          f"inventory={len(ctx['inventory'])} wanted={len(ctx['wanted'])}")
                found = 0
                skips = Counter()
                for trade in self.scrape():
                    if self._handle_trade(trade, ctx, skips):
                        found += 1
                        self._stats["alerts"] += 1
                # one summary line per scan carries the skip breakdown the
                # per-trade dlog lines used to hide behind debug mode
                msg = (f"scan complete - {found} new good deal(s)" if found else
                       "scan complete - no matching good deals")
                if skips:
                    msg += " | skipped: " + ", ".join(
                        f"{label} x{n}" for label, n in skips.most_common())
                self.log(msg)
                self._stats["activity"] = (f"Waiting {ALERT_INTERVAL}s until next scan "
                                           f"({self._stats['alerts']} alert(s) so far)")
            except Exception as e:
                self._stats["errors"] += 1
                self.log(f"scan failed: {e}")
            self.sleep(ALERT_INTERVAL)
