"""Adurite market helpers: valued-item load, market fetch, deal matching.

Port of Adurite Alerter/Alerter.py pure logic. Network access is injected in
tests; the curl_cffi import stays lazy so unit tests do not require it.
"""
import math
import re
import time
import urllib.parse
from collections import Counter

import requests

# itemdetails now comes from core.catalog (single cached fetch for the app).
ADURITE_MARKET_URL = "https://adurite.com/api/market/limiteds"
MAX_RATE = 10.0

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
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def bounded_rate(value):
    """Fail closed on invalid settings, including non-finite values."""
    number = None if isinstance(value, bool) else _as_number(value)
    return min(number, MAX_RATE) if number and number > 0 else 0.0


_MD_SPECIALS = "\\`*_~|[]()>#<"
def _md_escape(text, limit=80):
    """Single-line, markdown-inert version of untrusted listing text:
    control chars stripped, Discord formatting metachars backslash-escaped.
    The bound counts OUTPUT chars and never splits an escape pair (a trailing
    backslash would itself escape the next markdown char)."""
    s = re.sub(r"[\x00-\x1f\x7f]", " ", str(text or ""))
    out = []
    used = 0
    for c in s:
        chunk = "\\" + c if c in _MD_SPECIALS else c
        if used + len(chunk) > limit:
            break
        out.append(chunk)
        used += len(chunk)
    return "".join(out)


def fetch_valued_items(fetcher=None, snipe_mode=True, snipe_ids=(),
                       min_value=None, max_value=None, blacklist_ids=()):
    """Load Rolimons assets+bundles once, indexed by item id string.

    Shares core.catalog's 30-minute cache: the poster/alerts tabs usually
    populated it already, so this normally costs no request at all.
    Blacklisted ids are dropped in BOTH modes.
    """
    from core.catalog import get_catalog
    raw = get_catalog(fetcher)
    from core.catalog import bundle_ids
    bundles = {str(item_id) for item_id in bundle_ids()}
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
                               "sniped": True, "is_bundle": item_id in bundles}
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
                           "sniped": False, "is_bundle": item_id in bundles}
    return valued


class MarketAccessDenied(Exception):
    """A refused request needs attention before another scan."""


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
            if resp.status_code in (401, 403):
                # Never forward provider error bodies, cookies, or request IDs.
                headers_in = getattr(resp, "headers", {})
                if resp.status_code == 403 and (
                        headers_in.get("cf-mitigated") == "challenge" or
                        ("text/html" in headers_in.get("content-type", "").lower()
                         and "cf-error-details" in getattr(resp, "text", "")[:65536]
                         and "cloudflare" in headers_in.get("server", "").lower())):
                    raise MarketAccessDenied("Cloudflare blocked Adurite access (403).")
                raise MarketAccessDenied(f"Adurite denied access ({resp.status_code}).")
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
            if not isinstance(data, dict) or data.get("success", True) is not True:
                return None
            block = data.get("items")
            if isinstance(block, list):
                # One row per copy. Keep each payment option's actual USD total.
                return [row for raw in block if (row := _limited_listing(raw))], 0.0
            try:
                rate = float(data["funds"]["rate"])
            except (KeyError, TypeError, ValueError):
                rate = 0.0
            inner = block.get("items") if isinstance(block, dict) else None
            if isinstance(inner, (dict, list)):
                rows = inner.values() if isinstance(inner, dict) else inner
                return [row for row in rows if isinstance(row, dict)], rate
            return None
        except MarketAccessDenied:
            raise
        except Exception:
            attempt += 1
            if sleep(rate_limit_wait):
                return None
    return None


def _price_cents(value):
    """Reject fractional cents instead of advertising a different price."""
    match = re.fullmatch(r"([0-9]{1,10})(?:\.([0-9]{1,2})0*)?", str(value).strip())
    if not match:
        return None
    return int(match[1]) * 100 + int((match[2] or "").ljust(2, "0")) or None


def _dollars(cents):
    return cents // 100 if cents % 100 == 0 else cents / 100


def _uaid_digits(value):
    """Keep exact decimal IDs, even beyond the safe integer range in JS."""
    if type(value) is int and 0 < value < 10**20:
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,19}", value):
        return value
    return None


_VISIBLE = ("show_uaid", "display_uaid", "uaid_public", "is_uaid_public", "uaid_visible")


def _visibility_conflict(listing):
    for field in _VISIBLE:
        if field in listing:
            value = listing[field]
            if type(value) not in (bool, int, str) or value not in (True, "1", "true"):
                return True
    for field in ("hide_uaid", "uaid_hidden", "uaid_private", "is_uaid_private"):
        if field in listing:
            value = listing[field]
            if type(value) not in (bool, int, str) or value not in (False, "0", "false"):
                return True
    return False


def public_uaid(listing):
    """Only legacy rows explicitly disclosing a numeric UAID use /uaid/."""
    if (not isinstance(listing, dict) or "ciiid_visible" in listing or "ciiid" in listing
            or not ("public_uaid" in listing or any(k in listing for k in _VISIBLE))
            or _visibility_conflict(listing)):
        return None
    uaid = _uaid_digits(listing.get("public_uaid", listing.get("uaid")))
    if "uaid" in listing and _uaid_digits(listing["uaid"]) != uaid:
        return None
    return uaid


def _copy_uuid(value):
    if (isinstance(value, str) and value != "00000000-0000-0000-0000-000000000000"
            and re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value)):
        return value.lower()
    return None


def public_ciiid(listing):
    """Mirror the storefront's disclosure rule for collectible instances."""
    if (isinstance(listing, dict) and listing.get("ciiid_visible") is True
            and listing.get("delivery_mode") == "automated" and not _visibility_conflict(listing)):
        return _copy_uuid(listing.get("ciiid"))
    return None


def history_url(uaid, *, ciiid=None):
    if ciiid is not None:
        copy = _copy_uuid(ciiid)
        return f"https://rolimons.com/ciiid/{copy}" if copy else None
    digits = _uaid_digits(uaid)
    return f"https://www.rolimons.com/uaid/{digits}" if digits else None


def _limited_listing(raw):
    """Normalize the limiteds feed without retaining seller profiles or hidden IDs."""
    if (not isinstance(raw, dict) or raw.get("type") != "limited"
            or raw.get("trade_only") is not False or not _uaid_digits(raw.get("listing_id"))
            or not isinstance(raw.get("purchase_options"), list)):
        return None
    item = raw.get("item")
    if (not isinstance(item, dict) or item.get("type") not in ("Asset", "Bundle")
            or not _uaid_digits(item.get("limited_id"))):
        return None
    offers = {}
    for option in raw["purchase_options"]:
        if (not isinstance(option, dict) or option.get("currency") != "USD"
                or option.get("kind") not in ("direct", "proxy")
                or not isinstance(option.get("providers"), list)):
            continue
        cents = _price_cents(option.get("total"))
        if not cents:
            continue
        seller = option.get("seller")
        if not seller and option["kind"] == "direct":
            seller = raw.get("seller")
        if (not isinstance(seller, dict) or not _uaid_digits(seller.get("id"))
                or not isinstance(seller.get("name"), str) or not seller["name"].strip()):
            continue
        key = (cents, str(seller["id"]), seller["name"])
        for provider in option["providers"]:
            if not isinstance(provider, str):
                continue
            method = {"adurite_pay": "aduritepay", "apple_pay": "applepay"}.get(provider, provider)
            if method in PAYMENT_LABELS:
                offer = offers.setdefault(key, {"numeric_price": _dollars(cents),
                                                "seller_name": seller["name"]})
                offer[method] = True
    copy = public_ciiid(raw)
    return {"listing_id": raw["listing_id"], "limited_id": item["limited_id"],
            "limited_type": item["type"], "alias": item.get("alias"), "rap": item.get("rap"),
            "delivery_mode": raw.get("delivery_mode"), "ciiid_visible": raw.get("ciiid_visible") is True,
            "ciiid": copy, "offers": list(offers.values())}


def _priced_listings(listings):
    for row in listings or ():
        if "offers" not in row:
            yield row
            continue
        if not isinstance(row["offers"], list):
            continue
        for offer in row["offers"]:
            # Copy identity and disclosure always belong to the parent listing.
            if not isinstance(offer, dict):
                continue
            methods = {k: offer.get(k) is True for k in PAYMENT_LABELS}
            yield {**row, **methods, "numeric_price": offer.get("numeric_price"),
                   "seller_name": offer.get("seller_name")}


def uaid_field_summary(listings):
    """Describe a successful scan without retaining IDs or listing contents."""
    fields = {}
    shared = 0
    for row in listings:
        shared += bool(public_ciiid(row) or public_uaid(row))
        for key, value in row.items():
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_]{1,36}", key):
                continue
            name = key.lower().replace("_", "")
            if "uaid" not in name and "userassetid" not in name and "ciiid" not in name:
                continue
            if key not in fields and len(fields) >= 10:
                continue
            kind = "digits" if _uaid_digits(value) else type(value).__name__
            if _copy_uuid(value):
                kind = "uuid"
            elif value is None:
                kind = "null"
            elif type(value) is bool:
                kind = "true" if value else "false"
            fields.setdefault(key, Counter())[kind] += 1
    shapes = ", ".join(
        f"{key}({', '.join(f'{kind}={n}' for kind, n in sorted(counts.items()))})"
        for key, counts in sorted(fields.items()))
    return f"UAID fields: {shapes or 'none'} | recognized public={shared}/{len(listings)}"


def listing_combo(listing):
    item_id = str(listing.get("limited_id") or "")
    price = _dollars(_price_cents(listing.get("numeric_price")) or 0)
    key = f"{listing.get('seller_name') or 'unknown'}:{item_id}:{price}"
    listing_id = listing.get("listing_id") or listing.get("option_id")
    if listing_id:
        key = f"{key}:{listing_id}"
    copy = public_ciiid(listing)
    if copy:
        return f"{key}:ciiid:{copy}"
    uaid = public_uaid(listing)
    return f"{key}:uaid:{uaid}" if uaid else key


def current_combos(listings):
    return {listing_combo(li) for li in _priced_listings(listings)}


def active_payment_labels(listing, toggles):
    labels = [label for field, label in PAYMENT_LABELS.items()
              if listing.get(field) and (toggles or {}).get(field, False)]
    # Stripe processes card payments. Don't list the same option twice.
    if ("offers" in listing and listing.get("stripe") and (toggles or {}).get("card")
            and "Stripe" not in labels and "Card" not in labels):
        labels.append("Card")
    return labels


def find_deals(listings, valued_items, max_rate, payment_toggles, log=None, *,
               public_uaid_only=False):
    """Cheapest qualifying listing per item id: rate <= max_rate and at
    least one enabled payment method. Snipe targets may use RAP as the
    rate basis when Rolimons value is absent. log (optional callable)
    receives a line for every rejected listing (debug use)."""
    max_rate = bounded_rate(max_rate)
    candidates = {}
    for listing in _priced_listings(listings):
        item_id = str(listing.get("limited_id") or "")
        if not item_id or item_id not in (valued_items or {}):
            if log:
                log(f"skip untracked item_id={item_id or '?'}")
            continue
        cents = _price_cents(listing.get("numeric_price"))
        if not cents:
            if log:
                log(f"skip {item_id}: invalid or non-positive price")
            continue
        price = _dollars(cents)
        labels = active_payment_labels(listing, payment_toggles)
        if not labels:
            if log:
                log(f"skip {item_id} @${price}: no enabled payment method")
            continue
        item = valued_items[item_id]
        is_bundle = bool(item.get("is_bundle"))
        listing_kind = listing.get("limited_type")
        if isinstance(listing_kind, str) and listing_kind.lower() in ("asset", "bundle"):
            if (listing_kind.lower() == "bundle") != is_bundle:
                if log:
                    log(f"skip {item_id}: listing/catalog item kind mismatch")
                continue
        raw_basis, basis_src = item.get("value"), "catalog Value"
        if not raw_basis:
            raw_basis, basis_src = item.get("rap"), "catalog RAP"
        if not raw_basis:
            raw_basis, basis_src = listing.get("rap"), "listing RAP"
        if not raw_basis:
            if log:
                log(f"skip {item_id} @${price}: no value/RAP basis")
            continue
        ref_value = (None
                     if isinstance(raw_basis, bool)
                        or not isinstance(raw_basis, (int, float))
                     else _as_number(raw_basis))
        if ref_value is None or ref_value <= 0:
            if log:
                log(f"skip {item_id} @${price}: invalid {basis_src} basis")
            continue
        rate = cents * 10 / ref_value
        if rate > max_rate:
            if log:
                log(f"skip {item_id} @${price}: rate ${rate:.2f}/1k > max ${max_rate}/1k")
            continue
        uaid = public_uaid(listing)
        ciiid = public_ciiid(listing)
        if public_uaid_only and not (uaid or ciiid):
            if log:
                log(f"skip {item_id} @${price}: no public UAID")
            continue
        previous = candidates.get(item_id)
        # Prefer the checkable copy only when prices tie.
        if previous and (previous["price"], not (previous["uaid"] or previous["ciiid"])) <= (
                price, not (uaid or ciiid)):
            continue
        candidates[item_id] = {
            "listing_id": (listing.get("listing_id") or listing.get("option_id")
                           or f"{item_id}:{price}"),
            "item_id": item_id,
            "uaid": uaid,
            "ciiid": ciiid,
            "is_bundle": is_bundle,
            "name": item.get("name"),
            "alias": listing.get("alias") or "",
            "value": item.get("value") or 0,
            "rap": item.get("rap") or listing.get("rap") or 0,
            "price": price,
            "rate": round(rate, 4),
            "rate_basis": "Value" if item.get("value") else "RAP",
            "payment_labels": labels,
            "seller": listing.get("seller_name") or "unknown",
            "combo_key": listing_combo(listing),
            "sniped": bool(item.get("sniped", False)),
        }
    return list(candidates.values())


def adurite_link(deal, helper_links=False):
    """Plain homepage by default. An opt-in fragment stays out of the HTTP request."""
    home = "https://adurite.com/"
    if helper_links is not True:
        return home
    item = str(deal.get("item_id") or "")
    name = deal.get("name")
    cents = _price_cents(deal.get("price"))
    if (not cents or not re.fullmatch(r"[1-9][0-9]{0,19}", item)
            or not isinstance(name, str) or not 1 <= len(name.strip()) <= 120
            or not name.isprintable()):
        return home
    fields = {"limdex": 1, "id": item, "kind": "bundle" if deal.get("is_bundle") else "asset",
              "cents": cents, "name": name.strip()}
    listing = str(deal.get("listing_id") or "")
    # The local item:price fallback is not a listing identifier.
    if listing and listing != f"{item}:{deal['price']}":
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", listing):
            return home
        fields["listing"] = listing
    link = home + "#" + urllib.parse.urlencode(fields)
    return link if len(link) <= 512 else home


def _cv2_deal(deal, exchange_rate=0.0, user_id="", *, helper_links=False):
    """Adurite deal as a Components V2 container: item thumb section,
    stat lines, blacklist button. A missing item thumbnail is a build
    failure, not a degraded card."""
    import urllib.parse
    try:
        from core import thumbs as _th
        item_id = str(deal["item_id"])
        is_bundle = bool(deal.get("is_bundle"))
        url = _th.fetch_thumbnails(
            [item_id], bundle_ids={item_id} if is_bundle else ()).get(
            item_id, "")
    except Exception:
        url = ""
    if not url:
        raise RuntimeError(f"item thumbnail unavailable: {deal['item_id']}")
    ping = f"<@{user_id}> " if user_id else ""
    name = _md_escape(deal["name"])
    alias = _md_escape(deal.get("alias"))
    seller = _md_escape(deal["seller"])
    # code spans render backslashes literally - strip backticks out of the
    # label before it is wrapped in `code`, don't try to escape inside it
    pays = [_md_escape(p, 24).replace("`", "") for p in deal["payment_labels"]]
    inner = [
        {"type": 9, "components": [{"type": 10, "content":
            f"{ping}**[{name}](https://www.roblox.com/"
            f"{'bundles' if deal.get('is_bundle') else 'catalog'}/{deal['item_id']})**"
            f"{(' (' + alias + ')') if alias else ''}"}],
         "accessory": {"type": 11, "media": {"url": url}},
         "components2": None},
        {"type": 14}]
    _val = deal["value"] if (deal.get("value") or -1) > 0 else deal["rap"]
    _vlab = "Value" if (deal.get("value") or -1) > 0 else "RAP"
    inner[0]["components"].append({"type": 10, "content":
        (f"**${deal['price']:.2f}** - {_val:,} {_vlab}\n"
         f"-# ${deal['rate']:.4f}/1k {_vlab} · Adurite 18+\n"
         f"-# {'  '.join('`'+p+'`' for p in pays)}"
         + (f"\n-# Seller: {seller}" if len(pays) > 2
            else f" - Seller: {seller}"))})
    inner[0] = {"type": 9,
                "components": inner[0]["components"],
                "accessory": {"type": 11, "media": {"url": url}}}
    adurl = adurite_link(deal, helper_links)
    inner.append({"type": 1, "components": [
        {"type": 2, "style": 5, "label": "View on Adurite", "url": adurl},
        {"type": 2, "style": 5, "label": "Blacklist this item",
         "url": ("http://127.0.0.1:5100/api/blacklist"
                 f"?item_id={deal['item_id']}&name={urllib.parse.quote(str(deal['name']))}")}]})
    history = history_url(deal.get("uaid"), ciiid=deal.get("ciiid"))
    if history:
        if not deal.get("ciiid"):
            inner[0]["components"][1]["content"] += f"\n-# UAID: {deal['uaid']}"
        inner[-1]["components"].insert(1, {
            "type": 2, "style": 5, "label": "Item history", "url": history})
    color = 0xFF6B00 if deal.get("sniped") else 0x57F287
    return {"flags": 32768,
            "allowed_mentions": {"parse": [],
                                 "users": [user_id] if user_id else []},
            "components": [{"type": 17, "accent_color": color, "components": inner}]}


def send_discord_alert(webhook_url, payload, post=None,
                       bot_token="", bot_channel="", files=None, cv2=None):
    """Use the chosen Discord route. webhook_url/post/payload are kept for
    signature compatibility and never used. cv2 is required - there is no
    legacy fallback. True on a delivered post, HTTPError when Discord
    rejects it, False when credentials or the CV2 payload are missing."""
    if not cv2:
        raise ValueError("cv2 payload required - no legacy fallback exists")
    if not (bot_token and bot_channel):
        return False
    from core import discord_bot
    ok, status, _ = discord_bot.post(bot_token, bot_channel, cv2, files)
    if not ok:
        raise requests.HTTPError(f"discord {status}")
    return True
