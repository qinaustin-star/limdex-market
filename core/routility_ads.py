"""RoUtility trade-ad API and feed normalization."""
import json
import re
import time
from uuid import uuid4

import requests

from core import ad_valuation, rate_limits, routility_public, state
from core.routility_aliases import trade_bundle_ids as bundle_item_ids

ORIGIN = routility_public.ORIGIN
ADS = routility_public.ADS
FEED_SCOPE = routility_public.SCOPE
PAGE_SIZE = 24
MAX_PAGES = 5
MAX_ROBUX = 10**9
_COOKIE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,80}")
_COOKIE_VALUE = re.compile(r"[!-:<-~]{1,4096}")


class UnmappedTradeAdBundle(RuntimeError):
    def __init__(self, bundle_id):
        self.bundle_id = str(bundle_id)
        super().__init__(self.bundle_id)


def trade_ad_payload_ids(trade, bundle_ids, item_map):
    """Translate canonical bundle IDs for RoUtility only, preserving saved ads."""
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


def valid_robux_amount(value):
    return type(value) is int and 0 <= value <= MAX_ROBUX


def requires_routility(trade):
    return ad_valuation.has_cash(trade) or bool(trade.get("request_robux"))


def parse_session_header(header):
    """Parse pasted Cookie header pairs without accepting control characters."""
    if not isinstance(header, str) or len(header) > 16384 or not header.isascii():
        raise ValueError("Invalid RoUtility session cookies")
    if any(ord(char) < 32 and char != "\t" for char in header) or "\x7f" in header:
        raise ValueError("Invalid RoUtility session cookies")
    header = header.strip()
    if header.lower().startswith("cookie:"):
        header = header[7:].strip()
    pairs = header.removesuffix(";").split(";")
    if len(pairs) > 20:
        raise ValueError("Invalid RoUtility session cookies")
    jar = {}
    for pair in pairs:
        name, _, value = pair.strip().partition("=")
        if not _COOKIE_NAME.fullmatch(name) or not _COOKIE_VALUE.fullmatch(value) or name in jar:
            raise ValueError("Invalid RoUtility session cookies")
        jar[name] = value
    return jar


def load_session(manual_header=""):
    if manual_header:
        try:
            return parse_session_header(manual_header)
        except ValueError:
            return {}
    try:
        with open(state.store_path("routility-session.json"), encoding="utf-8") as source:
            jar = json.load(source)
        if isinstance(jar, dict) and len(jar) <= 20 and all(
            _COOKIE_NAME.fullmatch(name)
            and isinstance(value, str) and _COOKIE_VALUE.fullmatch(value)
            for name, value in jar.items()
        ):
            return jar
    except (OSError, ValueError):
        pass
    return {}


def post_ad(trade, player_id, cookies, admitted):
    """Check the signed-in account and server quota before attempting one post."""
    from rolimons_api import TAG_NAMES

    def get(session, path):
        response = session.get(ORIGIN + path, timeout=10, allow_redirects=False)
        if response.status_code not in (200, 429, 503):
            raise ValueError(f"RoUtility returned HTTP {response.status_code}")
        if response.status_code != 200:
            return response, {}
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Invalid RoUtility response")
        return response, payload

    def cooldown(response):
        delay, _ = rate_limits.rate_delay("routility", response.status_code,
                                          response.headers, fallback_delay=900)
        return time.time() + max(1, delay) if delay is not None else 0

    offering = [{"asset_id": str(item)} for item in trade["offering"]]
    requested = [{"asset_id": str(item)} for item in trade["asking_ids"]]
    requested += [{"type": "tag", "tag": TAG_NAMES[tag]} for tag in trade["asking_tags"]]
    if len(offering) > 4 or len(requested) > 4:
        return "skip", "RoUtility allows four items or tags per side", 0
    request_robux = trade.get("request_robux", 0)
    if not valid_robux_amount(request_robux):
        return "skip", "Invalid requested Robux amount", 0
    for slots, robux in ((offering, trade["offer_robux"]), (requested, request_robux)):
        if robux:
            slots.append({"asset_id": f"robux-{uuid4().hex}", "robux": robux})
    for slots, field in ((offering, "offer_usd"), (requested, "request_usd")):
        cash = ad_valuation.amount(trade.get(field, 0), cents=True)
        if cash is None:
            return "skip", "Invalid USD amount", 0
        if cash:
            slots.append({"asset_id": f"usd-{time.time_ns() // 1_000_000}-{uuid4().int % 1000}",
                          "usd": float(cash)})
    if not offering or not requested:
        return "skip", "RoUtility requires something on both sides", 0
    with requests.Session() as session:
        for name, value in cookies.items():
            session.cookies.set(name, value, domain="routility.io", secure=True)
        response, account = get(session, "/api/auth/me")
        if deadline := cooldown(response):
            return "cooldown", "RoUtility cooling down", deadline
        nested = account.get("roblox")
        nested = nested if isinstance(nested, dict) else {}
        account_id = account.get("roblox_id") or nested.get("roblox_id")
        if str(account_id) != str(player_id):
            return "skip", "RoUtility sign-in must match the poster's Roblox account", 0
        discord = account.get("discord")
        if ad_valuation.has_cash(trade) and not (isinstance(discord, dict) and discord.get("username")):
            return "skip", "RoUtility requires a linked Discord account for USD ads", 0
        response, quota = get(session, "/api/ads/mine")
        if deadline := cooldown(response):
            return "cooldown", "RoUtility cooling down", deadline
        deadline = rate_limits.number(quota.get("next_post_at")) or 0
        if deadline > time.time():
            return "cooldown", "RoUtility cooling down", deadline
        used, limit = quota.get("posted_24h"), quota.get("daily_limit")
        if type(used) is int and type(limit) is int and limit > 0 and used >= limit:
            return "cooldown", "RoUtility daily quota reached", time.time() + 900
        response, auth = get(session, "/api/auth/csrf")
        if deadline := cooldown(response):
            return "cooldown", "RoUtility cooling down", deadline
        csrf = auth.get("csrf")
        if not isinstance(csrf, str) or not re.fullmatch(r"[!-~]{1,4096}", csrf):
            return "skip", "RoUtility session needs to be synced", 0
        with admitted() as can_send:
            if not can_send:
                return "skip", "Stopped", 0
            response = session.post(
                ADS, json={"offering": offering, "looking_for": requested,
                           "note": "", "show_as": "roblox"},
                headers={"X-CSRF-Token": csrf, "Origin": ORIGIN,
                         "Referer": ORIGIN + "/trade-ads/create"},
                timeout=15, allow_redirects=False)
        if response.status_code in (200, 201):
            body = response.json()
            if isinstance(body, dict) and not body.get("error"):
                return "posted", "", 0
            return "failed", "RoUtility did not confirm the post", 0
        if deadline := cooldown(response):
            return "cooldown", "RoUtility cooling down", deadline
        return "failed", f"RoUtility returned HTTP {response.status_code}", 0


def normalize_ad(ad, tags, canonical_ids=None, *, include_cash=False):
    """Translate explicit trade slots without treating item USD estimates as cash."""
    if not isinstance(ad, dict) or ad.get("note"):
        return None
    ad_id = ad.get("id")
    player = str(ad.get("roblox_id"))
    created = ad.get("created_at")
    if (not isinstance(ad_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", ad_id)
            or not re.fullmatch(r"[1-9][0-9]{0,19}", player)
            or type(created) is not int or not 0 < created <= time.time() + 300):
        return None
    sides = []
    for key, robux_key in (("offering", "offering_robux"), ("looking_for", "looking_robux")):
        slots = ad.get(key)
        robux = ad.get(robux_key, 0)
        if not isinstance(slots, list) or not valid_robux_amount(robux):
            return None
        side = {"items": [], "tags": [], "robux": robux}
        for slot in slots:
            if not isinstance(slot, dict):
                return None
            asset = str(slot.get("asset_id"))
            if slot.get("type") == "tag" and key == "looking_for":
                tag = slot.get("tag")
                if not isinstance(tag, str) or tag not in tags:
                    return None
                side["tags"].append(tags[tag])
            elif asset.startswith("robux-"):
                if not robux:
                    amount = slot.get("robux")
                    if not valid_robux_amount(amount) or not amount:
                        return None
                    side["robux"] += amount
                    if side["robux"] > MAX_ROBUX:
                        return None
            elif include_cash and asset.startswith("usd-"):
                cash = ad_valuation.amount(slot.get("usd"), cents=True)
                if not cash:
                    return None
                side["usd"] = side.get("usd", 0) + cash
            elif slot.get("type") in (None, "item") and re.fullmatch(r"[1-9][0-9]{0,19}", asset):
                side["items"].append(int((canonical_ids or {}).get(asset, asset)))
            else:
                return None
        sides.append(side)
    name = str(ad.get("roblox_username") or player)[:64]
    return [ad_id, created, int(player), name, *sides]


def fetch_ads(since, stopped):
    """Fetch newest pages with an overlap for same-second ads and pending holds."""
    ads = {}
    for page in range(MAX_PAGES):
        if stopped():
            break
        response = routility_public.get(page=page)
        response.raise_for_status()
        payload = response.json()
        rows = payload.get("ads") if isinstance(payload, dict) else None
        if response.status_code != 200 or not isinstance(rows, list) or len(rows) > PAGE_SIZE:
            raise ValueError("Invalid RoUtility trade feed")
        for row in rows:
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                ads[row["id"]] = row
        if not since or len(rows) < PAGE_SIZE or any(
            isinstance(row, dict) and type(row.get("created_at")) is int
            and row["created_at"] < since for row in rows
        ):
            break
    return list(ads.values())
