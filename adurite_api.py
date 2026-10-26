"""Adurite market helpers: valued-item load, market fetch, deal matching.

Port of Adurite Alerter/Alerter.py pure logic. Network access is injected in
tests; the curl_cffi import stays lazy so unit tests do not require it.
"""
import time
import io
import urllib.parse
from datetime import datetime, timezone

import requests

# itemdetails now comes from core.catalog (single cached fetch for the app).
ADURITE_MARKET_URL = "https://adurite.com/api/market/roblox"

ADURITE_HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "en-US,en;q=0.9",
    "referer": "https://adurite.com/",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-origin",
    "user-agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/145.0.0.0 Safari/537.36"),
}

PAYMENT_LABELS = {
    "stripe": "Stripe",
    "paypal": "PayPal",
    "card": "Card",
    "applepay": "Apple Pay",
    "aduritepay": "Adurite Pay",
}


def _cf_get(*args, **kwargs):
    from curl_cffi import requests as cf
    return cf.get(*args, **kwargs)


def _as_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number


def fetch_valued_items(fetcher=None, snipe_mode=True, snipe_ids=(),
                       min_value=None, max_value=None, blacklist_ids=()):
    """Load Rolimons assets+bundles once, indexed by item id string.

    Shares core.catalog's 30-minute cache: the poster/alerts tabs usually
    populated it already, so this normally costs no request at all.
    Blacklisted ids are dropped in BOTH modes.
    """
    from core.catalog import get_catalog
    raw = get_catalog(fetcher)
    wanted = {str(i) for i in snipe_ids or []}
    banned = {str(i) for i in blacklist_ids or []}
    valued = {}
    for item_id, details in raw.items():
        if not isinstance(details, list) or len(details) < 4:
            continue
        if item_id in banned:
            continue
        name = details[0]
        rap = details[2] if isinstance(details[2], (int, float)) and details[2] > 0 else 0
        rap = int(rap)
        if snipe_mode:
            if item_id not in wanted:
                continue
            raw_value = details[3]
            value = (int(raw_value) if isinstance(raw_value, (int, float))
                     and raw_value > 0 else None)
            valued[item_id] = {"name": name, "value": value, "rap": rap,
                               "sniped": True}
            continue
        value = details[3]
        if not isinstance(value, (int, float)) or value <= 0:
            continue
        value = int(value)
        if min_value is not None and value < min_value:
            continue
        if max_value is not None and value > max_value:
            continue
        valued[item_id] = {"name": name, "value": value, "rap": rap,
                           "sniped": False}
    return valued


def fetch_market(fetcher=None, headers=None, cookies=None, max_retries=10,
                 rate_limit_wait=2, sleep=time.sleep):
    """Fetch Adurite listings with 429/HTTP retry behavior. Returns
    (listings, exchange_rate) or None after max_retries. sleep's return value
    is honored: pass BaseService.sleep and a stop request aborts the retries
    immediately instead of blocking Stop for minutes."""
    get = fetcher or _cf_get
    attempt = 0
    while attempt < max_retries:
        try:
            resp = get(ADURITE_MARKET_URL, headers=headers or ADURITE_HEADERS,
                       cookies=cookies or {}, impersonate="chrome120",
                       timeout=15)
            if resp.status_code == 429:
                attempt += 1
                if sleep(rate_limit_wait * attempt):
                    return None
                continue
            if not resp.ok:
                attempt += 1
                if sleep(rate_limit_wait):
                    return None
                continue
            data = resp.json()
            try:
                rate = float(data["funds"]["rate"])
            except (KeyError, TypeError, ValueError):
                rate = 0.0
            block = data.get("items", {})
            inner = block.get("items", {}) if isinstance(block, dict) else {}
            if isinstance(inner, dict):
                return list(inner.values()), rate
            return [], rate
        except Exception:
            attempt += 1
            if sleep(rate_limit_wait):
                return None
    return None


def listing_combo(listing):
    item_id = str(listing.get("limited_id") or "")
    price = _as_number(listing.get("numeric_price"))
    price = int(round(price)) if price is not None else 0
    return f"{listing.get('seller_name') or 'unknown'}:{item_id}:{price}"


def current_combos(listings):
    return {listing_combo(li) for li in listings or []}


def active_payment_labels(listing, toggles):
    return [label for field, label in PAYMENT_LABELS.items()
            if listing.get(field) and (toggles or {}).get(field, False)]


def find_deals(listings, valued_items, max_rate, payment_toggles, log=None):
    """Cheapest qualifying listing per item id: rate <= max_rate and at
    least one enabled payment method. Snipe targets may use RAP as the
    rate basis when Rolimons value is absent. log (optional callable)
    receives a line for every rejected listing (debug use)."""
    candidates = {}
    for listing in listings or []:
        item_id = str(listing.get("limited_id") or "")
        if not item_id or item_id not in (valued_items or {}):
            if log:
                log(f"skip untracked item_id={item_id or '?'}")
            continue
        price = _as_number(listing.get("numeric_price"))
        if price is None:
            if log:
                log(f"skip {item_id}: no numeric price")
            continue
        price = int(round(price))
        if price <= 0:
            if log:
                log(f"skip {item_id}: non-positive price {price}")
            continue
        labels = active_payment_labels(listing, payment_toggles)
        if not labels:
            if log:
                log(f"skip {item_id} @${price}: no enabled payment method")
            continue
        item = valued_items[item_id]
        ref_value = item.get("value") or item.get("rap") or listing.get("rap") or 0
        if not ref_value:
            if log:
                log(f"skip {item_id} @${price}: no value/RAP basis")
            continue
        rate = (price / ref_value) * 1000
        if rate > max_rate:
            if log:
                log(f"skip {item_id} @${price}: rate ${rate:.2f}/1k > max ${max_rate}/1k")
            continue
        deal = {
            "listing_id": (listing.get("listing_id") or listing.get("option_id")
                           or f"{item_id}:{price}"),
            "item_id": item_id,
            "name": item.get("name"),
            "alias": listing.get("alias") or "",
            "value": item.get("value") or 0,
            "rap": item.get("rap") or listing.get("rap") or 0,
            "price": price,
            "rate": round(rate, 4),
            "rate_basis": "Value" if item.get("value") else "RAP",
            "payment_labels": labels,
            "seller": listing.get("seller_name") or "unknown",
            "combo_key": f"{listing.get('seller_name') or 'unknown'}:{item_id}:{price}",
            "sniped": bool(item.get("sniped", False)),
        }
        if item_id not in candidates or price < candidates[item_id]["price"]:
            candidates[item_id] = deal
    return list(candidates.values())


def create_discord_payload(deal, exchange_rate=0.0, discord_user_id="",
                           roblox_username=""):
    item_url = f"https://www.roblox.com/catalog/{deal['item_id']}"
    adurite_url = ("https://adurite.com/?autosearch=" +
                   urllib.parse.quote(deal["name"]) +
                   f"&autoclick={deal['item_id']}&autoprice={deal['price']}"
                   f"&autouser={urllib.parse.quote(roblox_username or '')}")
    payments = "  ".join(f"`{p}`" for p in deal["payment_labels"])
    value = f"`{deal['value']:,}`" if deal["value"] else "`N/A (RAP-based)`"
    payload = {
        "embeds": [{
            "title": f"{'🎯  ' if deal.get('sniped') else '🔥  '}{deal['name']}"
                     f"{' (' + deal['alias'] + ')' if deal.get('alias') else ''}",
            "url": adurite_url,
            "color": 0xFF6B00 if deal.get("sniped") else 0x57F287,
            "fields": [
                {"name": "💵 Price", "value": f"`${deal['price']:.2f}`", "inline": True},
                {"name": "📈 Value", "value": value, "inline": True},
                {"name": "📉 RAP", "value": f"`{deal['rap']:,}`", "inline": True},
                {"name": "⚡ Rate",
                 "value": f"`${deal['rate']:.4f}` / 1k {deal.get('rate_basis', 'Value')}",
                 "inline": True},
                {"name": "🛒 Payment", "value": payments, "inline": True},
                {"name": "👤 Seller", "value": f"`{deal['seller']}`", "inline": True},
                {"name": "🆔 Limited ID",
                 "value": f"[{deal['item_id']}]({item_url})",
                 "inline": True},
            ],
            "footer": {"text": ("Adurite Alerter • " +
                                datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") +
                                f" UTC  •  Rate: {exchange_rate}")},
        }],
        "components": [{"type": 1, "components": [{
            "type": 2, "style": 5, "label": "🚫 Blacklist this item",
            "url": ("http://127.0.0.1:5100/api/blacklist"
                    f"?item_id={deal['item_id']}"
                    f"&name={urllib.parse.quote(deal['name'] or '')}")}]}],
    }
    try:
        from core import thumbs as _thumbs
        thumbs = _thumbs.fetch_thumbnails([deal["item_id"]])
        if thumbs:
            payload["embeds"][0]["thumbnail"] = \
                {"url": thumbs[str(deal["item_id"])]}
    except Exception:
        pass
    if discord_user_id:
        payload["content"] = f"<@{discord_user_id}>"
    return payload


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


def render_deal_card(deal):
    # item thumbnail + stat rows -> PNG bytes
    from PIL import Image, ImageDraw, ImageFont
    try:
        fb = ImageFont.truetype("segoeuib.ttf", 18)
        fl = ImageFont.truetype("segoeui.ttf", 12)
        fg = ImageFont.truetype("segoeuib.ttf", 14)
    except OSError:
        fb = fl = fg = ImageFont.load_default()
    pad, W, H = 16, 520, 190
    im = Image.new("RGB", (W, H), (28, 30, 38))
    d = ImageDraw.Draw(im)
    pic = _img_for(deal["item_id"])
    if pic:
        bx = W - pad - 150
        d.rounded_rectangle([bx, pad, bx + 150, pad + 150], radius=10, fill=(38, 41, 51))
        pic.thumbnail((140, 140))
        im.paste(pic, (bx + (150 - pic.width) // 2, pad + (150 - pic.height) // 2), pic)
    x = pad
    d.text((x, pad), str(deal["name"])[:38], font=fb, fill=(245, 245, 250))
    rows = [("Price", f"${0:.2f}".format(deal["price"])),
            ("Value", "{0:,}".format(deal["value"]) if deal.get("value") else "N/A"),
            ("RAP", "{0:,}".format(deal["rap"])),
            ("Rate", "${0:.4f}/1k {1}".format(deal["rate"], deal.get("rate_basis", "Value"))),
            ("Payment", "  ".join(deal["payment_labels"])),
            ("Seller", str(deal["seller"]))]
    y = pad + 30
    for label, val in rows:
        d.text((x, y), label, font=fl, fill=(150, 153, 164))
        d.text((x + 70, y), val, font=fg, fill=(88, 205, 105) if label in ("Value", "RAP") else (235, 237, 242))
        y += 22
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def _cv2_deal(deal, exchange_rate=0.0, user_id=""):
    """Adurite deal as a Components V2 container: item thumb section,
    stat lines, blacklist button."""
    import urllib.parse
    url = ""
    try:
        from core import thumbs as _th
        url = _th.fetch_thumbnails([deal["item_id"]]).get(str(deal["item_id"]), "")
    except Exception:
        pass
    ping = f"<@{user_id}> " if user_id else ""
    inner = [
        {"type": 9, "components": [{"type": 10, "content":
            f"{ping}**[{deal['name']}](https://www.roblox.com/catalog/{deal['item_id']})**"
            f"{(' (' + deal['alias'] + ')') if deal.get('alias') else ''}"}],
         "accessory": {"type": 11, "media": {"url": url}} if url else None,
         "components2": None},
        {"type": 14}]
    _val = deal["value"] if (deal.get("value") or -1) > 0 else deal["rap"]
    _vlab = "Value" if (deal.get("value") or -1) > 0 else "RAP"
    inner[0]["components"].append({"type": 10, "content":
        (f"**${deal['price']:.2f}** - {_val:,} {_vlab}\n"
         f"-# ${deal['rate']:.4f}/1k {_vlab}\n"
         f"-# {'  '.join('`'+p+'`' for p in deal['payment_labels'])}"
         + (f"\n-# Seller: {deal['seller']}" if len(deal["payment_labels"]) > 2
            else f" - Seller: {deal['seller']}"))})
    inner[0] = {"type": 9,
                "components": inner[0]["components"],
                "accessory": {"type": 11, "media": {"url": url}} if url else
                {"type": 2, "style": 5, "label": "Item",
                 "url": f"https://www.roblox.com/catalog/{deal['item_id']}"}}
    adurl = ("https://adurite.com/?autosearch=" +
             urllib.parse.quote(deal["name"]) +
             f"&autoclick={deal['item_id']}&autoprice={deal['price']}")
    inner.append({"type": 1, "components": [
        {"type": 2, "style": 5, "label": "View on Adurite", "url": adurl},
        {"type": 2, "style": 5, "label": "Blacklist this item",
         "url": ("http://127.0.0.1:5100/api/blacklist"
                 f"?item_id={deal['item_id']}&name={urllib.parse.quote(str(deal['name']))}")}]})
    color = 0xFF6B00 if deal.get("sniped") else 0x57F287
    return {"flags": 32768,
            "allowed_mentions": {"users": [user_id] if user_id else []},
            "components": [{"type": 17, "accent_color": color, "components": inner}]}


def send_discord_alert(webhook_url, payload, post=None,
                       bot_token="", bot_channel="", files=None, cv2=None):
    if bot_token and bot_channel:
        from core import discord_bot
        ok, status, _ = discord_bot.post(bot_token, bot_channel, cv2 or payload, files)
        class _R:
            def raise_for_status(self):
                if not ok:
                    raise requests.HTTPError(f"discord {status}")
        return _R()
    post = post or requests.post
    response = post(webhook_url, json=payload, timeout=10)
    response.raise_for_status()
    return True
