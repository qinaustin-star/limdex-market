import requests                        # used only for Discord webhook (no Cloudflare)
from curl_cffi import requests as cf   # Chrome TLS fingerprint spoofing for Adurite
import time
import json
import logging
import urllib.parse
from datetime import datetime, timezone

# ──────────────────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("adurite-alerter")

# ══════════════════════════════════════════════════════════════════════════════
#  CONFIGURATION  ← Edit everything below this line
# ══════════════════════════════════════════════════════════════════════════════

DISCORD_WEBHOOK_URL = ""
DISCORD_USER_ID = ""
ROBLOX_USERNAME = ""  # Used by the Tampermonkey Auto-buyer

# Value filters (Rolimons value — set to None to disable)
MIN_VALUE = 1000    # Minimum item value to consider
MAX_VALUE = 150000    # Maximum item value (None = no cap)

# Rate filter: maximum USD per 1,000 Rolimons value
# e.g. 3.50 means you pay at most $3.50 for every 1,000 value
MAX_RATE = 3.2     # USD per 1,000 value

# Poll interval
POLL_INTERVAL = 2   # seconds between Adurite requests

# Rate-limit retry settings
RATE_LIMIT_WAIT = 2     # seconds to wait between retries
MAX_RETRIES     = 10    # max retry attempts per request

# Payment method toggles — set False to skip listings that only offer that method
PAYMENT_TOGGLES = {
    "stripe":     True,   # Credit/debit card via Stripe
    "paypal":     True,   # PayPal
    "card":       True,   # Generic card
    "applepay":   True,   # Apple Pay
    "aduritepay": False,   # Adurite balance / gift cards
}

# ── Browser-like headers ──────────────────────────────────────────────────────
ADURITE_HEADERS = {
    "accept":             "application/json, text/plain, */*",
    "accept-encoding":    "gzip, deflate, br, zstd",
    "accept-language":    "en-US,en;q=0.9,de;q=0.8",
    "referer":            "https://adurite.com/",
    "sec-ch-ua":          '"Not:A-Brand";v="99", "Google Chrome";v="145", "Chromium";v="145"',
    "sec-ch-ua-mobile":   "?0",
    "sec-ch-ua-platform": '"Windows"',
    "sec-fetch-dest":     "empty",
    "sec-fetch-mode":     "cors",
    "sec-fetch-site":     "same-origin",
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/145.0.0.0 Safari/537.36"
    ),
}

ADURITE_COOKIES = {}

# Tracks active alerts so we don't spam the same deal while it remains on the market
active_alerts: set = set()


# ──────────────────────────────────────────────────────────────────────────────
#  STEP 1 – Fetch valued items from Rolimons (called once at startup)
# ──────────────────────────────────────────────────────────────────────────────

def fetch_valued_items() -> dict[str, dict]:
    log.info("Fetching item details from Rolimons …")
    url = "https://api.rolimons.com/items/v2/itemdetails"
    try:
        resp = cf.get(url, impersonate="chrome120", timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        log.error("Failed to fetch Rolimons data: %s", exc)
        raise SystemExit(1)

    items_raw = data.get("items", {})
    valued: dict[str, dict] = {}

    for item_id, details in items_raw.items():
        # [Name, Acronym, Rap, Value, DefaultValue, Demand, Trend, Projected, Hyped, Rare]
        if not isinstance(details, list) or len(details) < 4:
            continue
        value = details[3]
        if not isinstance(value, (int, float)) or value <= 0:
            continue
        value = int(value)

        if MIN_VALUE is not None and value < MIN_VALUE:
            continue
        if MAX_VALUE is not None and value > MAX_VALUE:
            continue

        valued[item_id] = {"name": details[0], "value": value}

    log.info("Found %d valued items in the configured value range.", len(valued))
    return valued


# ──────────────────────────────────────────────────────────────────────────────
#  STEP 2 – Fetch Adurite market
# ──────────────────────────────────────────────────────────────────────────────

def fetch_adurite_market() -> tuple[list[dict], float] | None:
    url = "https://adurite.com/api/market/roblox"
    attempt = 0

    while attempt < MAX_RETRIES:
        try:
            resp = cf.get(
                url,
                headers=ADURITE_HEADERS,
                cookies=ADURITE_COOKIES,
                impersonate="chrome120",
                timeout=15,
            )

            if resp.status_code == 429:
                attempt += 1
                wait = RATE_LIMIT_WAIT * attempt
                log.warning("Rate-limited (429). Waiting %ds … (attempt %d/%d)", wait, attempt, MAX_RETRIES)
                time.sleep(wait)
                continue

            if not resp.ok:
                log.error("HTTP %d from Adurite – %s (attempt %d/%d)", resp.status_code, resp.text[:120], attempt + 1, MAX_RETRIES)
                attempt += 1
                time.sleep(RATE_LIMIT_WAIT)
                continue

            data = resp.json()

            exchange_rate = 0.0
            try:
                exchange_rate = float(data["funds"]["rate"])
            except (KeyError, TypeError, ValueError):
                pass

            items_block = data.get("items", {})
            if isinstance(items_block, dict):
                inner = items_block.get("items", {})
                if isinstance(inner, dict):
                    return list(inner.values()), exchange_rate

            return [], exchange_rate

        except Exception as exc:
            attempt += 1
            log.warning("Request error: %s – retry %d/%d", exc, attempt, MAX_RETRIES)
            time.sleep(RATE_LIMIT_WAIT)

    log.error("Adurite market fetch failed after %d attempts.", MAX_RETRIES)
    return None


# ──────────────────────────────────────────────────────────────────────────────
#  STEP 3 – Find deals
# ──────────────────────────────────────────────────────────────────────────────

def active_payment_labels(listing: dict) -> list[str]:
    label_map = {
        "stripe":     "Stripe",
        "paypal":     "PayPal",
        "card":       "Card",
        "applepay":   "Apple Pay",
        "aduritepay": "Adurite Pay",
    }
    return [label for field, label in label_map.items()
            if listing.get(field) and PAYMENT_TOGGLES.get(field, False)]


def find_deals(listings: list[dict], valued_items: dict[str, dict]) -> list[dict]:
    # Collect all qualifying deals first
    candidates: dict[str, dict] = {}  # item_id -> best (lowest price) deal so far

    for listing in listings:
        item_id = str(listing.get("limited_id") or "")
        if not item_id or item_id not in valued_items:
            continue

        try:
            # Adurite's API sometimes returns decimals like 1348.12, but the site displays $1,348
            price = int(round(float(listing.get("numeric_price") or 0)))
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue

        seller = listing.get("seller_name") or "unknown"
        combo_key = f"{seller}:{item_id}:{price}"

        listing_id = listing.get("listing_id") or listing.get("option_id") or f"{item_id}:{price}"

        payment_labels = active_payment_labels(listing)
        if not payment_labels:
            continue

        value = valued_items[item_id]["value"]
        rate  = (price / value) * 1000   # USD per 1,000 Rolimons value

        if rate > MAX_RATE:
            continue

        deal = {
            "listing_id":     listing_id,
            "item_id":        item_id,
            "name":           valued_items[item_id]["name"],
            "alias":          listing.get("alias") or "",
            "value":          value,
            "rap":            listing.get("rap") or 0,
            "price":          price,
            "rate":           round(rate, 4),
            "payment_labels": payment_labels,
            "seller":         seller,
            "combo_key":      combo_key,
        }

        # Keep only the cheapest listing per item
        if item_id not in candidates or price < candidates[item_id]["price"]:
            candidates[item_id] = deal

    return list(candidates.values())


# ──────────────────────────────────────────────────────────────────────────────
#  STEP 4 – Send Discord alert
# ──────────────────────────────────────────────────────────────────────────────

def send_discord_alert(deal: dict, exchange_rate: float = 0.0) -> None:
    item_url    = f"https://www.roblox.com/catalog/{deal['item_id']}"
    
    encoded_name = urllib.parse.quote(deal['name'])
    encoded_user = urllib.parse.quote(ROBLOX_USERNAME)
    adurite_url = f"https://adurite.com/?autosearch={encoded_name}&autoclick={deal['item_id']}&autoprice={deal['price']}&autouser={encoded_user}"
    
    alias_part  = f" ({deal['alias']})" if deal["alias"] else ""
    payments_str = "  ".join(f"`{p}`" for p in deal["payment_labels"])

    embed = {
        "title":  f"🔥  {deal['name']}{alias_part}",
        "url":    adurite_url,
        "color":  0x57F287,
        "fields": [
            {"name": "💵 Price",      "value": f"`${deal['price']:.2f}`",               "inline": True},
            {"name": "📈 Value",      "value": f"`{deal['value']:,}`",                   "inline": True},
            {"name": "📉 RAP",        "value": f"`{deal['rap']:,}`",                     "inline": True},
            {"name": "⚡ Rate",       "value": f"`${deal['rate']:.4f}` / 1k value",      "inline": True},
            {"name": "🛒 Payment",    "value": payments_str,                             "inline": True},
            {"name": "👤 Seller",     "value": f"`{deal['seller']}`",                    "inline": True},
            {"name": "🆔 Limited ID", "value": f"[{deal['item_id']}]({item_url})",       "inline": True},
        ],
        "footer": {"text": f"Adurite Alerter • {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC  •  Rate: {exchange_rate}"},
    }

    payload = {"embeds": [embed]}
    if DISCORD_USER_ID:
        payload["content"] = f"<@{DISCORD_USER_ID}>"

    try:
        resp = requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=10)
        if resp.status_code in (200, 204):
            log.info("✅  Alert sent for %s  (rate $%.4f/1kv, price $%.2f)", deal["name"], deal["rate"], deal["price"])
        else:
            log.warning("Discord returned %d: %s", resp.status_code, resp.text[:200])
    except Exception as exc:
        log.error("Failed to send Discord alert: %s", exc)


# ──────────────────────────────────────────────────────────────────────────────
#  MAIN LOOP
# ──────────────────────────────────────────────────────────────────────────────

def send_startup_message():
    """Send a startup message to Discord to visually indicate a new run."""
    embed = {
        "title": "🟢 Adurite Alerter Started",
        "description": "The monitor is now active and scanning for deals.\n"
                       f"**Limits:** ≤ ${MAX_RATE:.2f} per 1k value\n"
                       f"**Values:** {MIN_VALUE} to {MAX_VALUE}",
        "color": 0x3498DB,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }
    
    # Note: Standard Discord Webhooks cannot delete previous messages.
    # To bulk-delete messages, a full Discord Bot (with a bot token and Manage Messages permission) is required.
    
    try:
        requests.post(DISCORD_WEBHOOK_URL, json={"embeds": [embed]}, timeout=10)
    except Exception as exc:
        log.error("Failed to send startup Discord alert: %s", exc)

def main() -> None:
    log.info("═" * 60)
    log.info("  Adurite Deal Alerter")
    log.info("  Min Value : %s", MIN_VALUE)
    log.info("  Max Value : %s", MAX_VALUE)
    log.info("  Max Rate  : $%s USD / 1,000 value", MAX_RATE)
    log.info("  Interval  : %ds", POLL_INTERVAL)
    log.info("  Payments  : %s", ", ".join(k for k, v in PAYMENT_TOGGLES.items() if v))
    log.info("═" * 60)

    send_startup_message()
    valued_items = fetch_valued_items()

    poll_count = 0
    while True:
        poll_count += 1
        log.info("[Poll #%d] Fetching Adurite market …", poll_count)

        result = fetch_adurite_market()
        if result is None:
            log.error("Skipping this cycle due to fetch failure.")
        else:
            listings, exchange_rate = result
            
            # 1. Update our active alerts list by intersecting with CURRENT market combos
            # If an item we alerted on disappears from the API, we forget it and can alert again later.
            current_api_combos = set()
            for li in listings:
                seller = li.get('seller_name') or 'unknown'
                item_id = str(li.get('limited_id') or '')
                try:
                    price = int(round(float(li.get('numeric_price') or 0)))
                except (TypeError, ValueError):
                    price = 0
                current_api_combos.add(f"{seller}:{item_id}:{price}")

            active_alerts.intersection_update(current_api_combos)

            deals = find_deals(listings, valued_items)

            # Filter out deals we already have an active alert for
            new_deals = [d for d in deals if d["combo_key"] not in active_alerts]
            
            log.info("  %d / %d listings passed the check. (%d are new)", len(deals), len(listings), len(new_deals))

            if new_deals:
                log.info("  🔥 %d NEW deal(s) found!", len(new_deals))
                for deal in new_deals:
                    send_discord_alert(deal, exchange_rate)
                    active_alerts.add(deal["combo_key"])
            else:
                log.info("  No new deals this cycle.")

        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()



