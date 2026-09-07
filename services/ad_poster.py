r"""Ad Poster service: Google Sheet trades -> rotating Rolimons trade ads.

Port of Trade Ad Poster.py as a service thread (config from data/config.json,
names cache shared via rolimons_api, ring log via BaseService).
"""
import csv
import random
import time
from collections import Counter
from io import StringIO

import requests

from core import state
from rolimons_api import (fetch_item_names, get_item_name, load_item_names_cache,
                          parse_tags, post_trade_ad, roli_verification_expiry,
                          tag_names)
from services.base import BaseService


def parse_item_ids(id_string):
    """Comma-separated ids -> ([ids incl __RANDOM__], robux)."""
    if not id_string or not isinstance(id_string, str):
        return [], 0
    ids, robux = [], 0
    for part in id_string.split(","):
        part = part.strip().lower()
        if not part:
            continue
        if part.startswith("robux "):
            try:
                robux = int(part.replace("robux ", "").strip())
            except ValueError:
                pass
        elif "x" in part:
            try:
                item_str, quantity_str = part.split("x", 1)
                quantity = int(quantity_str.strip())
                quantity = min(quantity, 10)
                if item_str.strip() == "random":
                    ids.extend(["__RANDOM__"] * quantity)
                else:
                    ids.extend([int(item_str.strip())] * quantity)
            except ValueError:
                pass
        elif part == "random":
            ids.append("__RANDOM__")
        elif part.isdigit():
            ids.append(int(part))
    return ids, robux


def parse_trades(tsv_content):
    """TSV -> [{name, offering, offer_robux, asking_ids, asking_tags}].

    Offering/asking capped at 4 items (Rolimons restriction)."""
    trades = []
    for row in csv.DictReader(StringIO(tsv_content), delimiter="\t"):
        try:
            offering_ids, offer_robux = parse_item_ids(row.get("Offering", ""))
            asking_input = row.get("Asking", "")
            asking_ids, _ = parse_item_ids(asking_input)
            asking_tags = [t for t in parse_tags(asking_input)]
            asking_ids = [x for x in asking_ids if isinstance(x, int)]
            offering_ids = offering_ids[:4]
            asking_ids = asking_ids[:4]
            if offering_ids or asking_ids or asking_tags or offer_robux:
                trades.append({
                    "name": row.get("Trade Ad Name", "Unnamed Trade"),
                    "offering": offering_ids,
                    "offer_robux": offer_robux,
                    "asking_ids": asking_ids,
                    "asking_tags": asking_tags,
                })
        except Exception:
            continue
    return trades


def fetch_collectibles(player_id):
    """Off-hold collectible copies (note: 100/page, no pagination - parity)."""
    url = (f"https://inventory.roblox.com/v1/users/{player_id}/assets/"
           f"collectibles?limit=100&sortOrder=Asc")
    try:
        r = requests.get(url, timeout=10)
        if r.status_code == 200:
            return r.json().get("data", [])
        return []
    except Exception:
        return []


def resolve_offer_items(offer_items, collectibles):
    """Validate fixed items are off-hold; fill __RANDOM__ slots.

    Returns resolved id list, or None when a fixed item lacks off-hold copies.
    """
    counts = Counter()
    for item in collectibles:
        if item.get("isOnHold"):
            continue
        counts[item.get("assetId")] += 1
    fixed_counts = Counter(x for x in offer_items if x != "__RANDOM__")
    for asset_id, count in fixed_counts.items():
        if counts[asset_id] < count:
            return None
        counts[asset_id] -= count
    if "__RANDOM__" not in offer_items:
        return [x for x in offer_items if x != "__RANDOM__"]
    pool = []
    for asset_id, count in counts.items():
        if count > 0:
            pool.extend([asset_id] * count)
    random.shuffle(pool)
    resolved = []
    for item in offer_items:
        if item == "__RANDOM__":
            if pool:
                choice = random.choice(pool)
                resolved.append(choice)
                pool.remove(choice)
        else:
            resolved.append(item)
    return resolved


def _describe(trade):
    offering = [get_item_name(x) for x in trade["offering"]]
    if trade.get("offer_robux", 0) > 0:
        offering.append(f"{trade['offer_robux']} Robux")
    asking = [get_item_name(x) for x in trade["asking_ids"]] + tag_names(trade["asking_tags"])
    return (", ".join(offering) or "None"), (", ".join(asking) or "None")


def send_to_discord(webhook_url, trade, success=True):
    if not webhook_url:
        return
    from datetime import datetime, timezone
    offering, asking = _describe(trade)
    embed = {
        "title": f"{'Posted' if success else 'Failed'}: {trade['name']}",
        "color": 0x00FF00 if success else 0xFF0000,
        "fields": [{"name": "Offering", "value": offering, "inline": True},
                   {"name": "Asking", "value": asking, "inline": True}],
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "footer": {"text": "Rolimons App - Ad Poster"},
    }
    try:
        requests.post(webhook_url, json={"embeds": [embed]}, timeout=5)
    except Exception:
        pass


class AdPosterService(BaseService):
    NAME = "poster"

    def _cfg(self):
        from core import config as core_config
        return core_config.ensure_ready().get("poster", {})

    def _post_one(self, trade, cfg, player_id, roli):
        trade = dict(trade)
        self.dlog(f"post_one '{trade['name']}': offering={trade['offering']} "
                  f"robux={trade.get('offer_robux', 0)} asking={trade['asking_ids']} "
                  f"tags={trade['asking_tags']} test={bool(cfg.get('test_mode'))}")
        collectibles = fetch_collectibles(player_id)
        self.dlog(f"post_one '{trade['name']}': {len(collectibles)} collectible "
                  f"copies fetched")
        resolved = resolve_offer_items(trade["offering"], collectibles)
        if resolved is None:
            self.dlog(f"post_one '{trade['name']}': resolve FAILED "
                      f"(fixed item on hold or missing)")
            self.log(f"skip '{trade['name']}' - fixed item on hold or missing")
            return "skip"
        self.dlog(f"post_one '{trade['name']}': resolved offering={resolved}")
        trade["offering"] = resolved
        webhook = cfg.get("webhook_url") if cfg.get("use_webhook") else None
        if cfg.get("test_mode"):
            off, ask = _describe(trade)
            self.log(f"TEST - would post '{trade['name']}' | offering: {off} | asking: {ask}")
            send_to_discord(webhook, trade, success=True)
            self.dlog(f"post_one '{trade['name']}': test webhook "
                      f"{'sent' if webhook else 'skipped (no webhook)'}")
            return "posted"
        ok, msg = post_trade_ad(trade, player_id, roli)
        self.dlog(f"post_one '{trade['name']}': createad ok={ok} msg={msg}")
        self.log(f"{'posted' if ok else 'FAILED'} '{trade['name']}'{'' if ok else ' - ' + msg}")
        self._stats["posted" if ok else "errors"] = \
            self._stats.get("posted" if ok else "errors", 0) + 1
        send_to_discord(webhook, trade, success=ok)
        self.dlog(f"post_one '{trade['name']}': result webhook "
                  f"{'sent' if webhook else 'skipped (no webhook)'}")
        return "posted" if ok else "failed"

    def run(self):
        cfg = self._cfg()
        from core import config as core_config
        full = core_config.ensure_ready()
        self._debug_cfg = full
        cfg = dict(cfg, webhook_url=core_config.shared_webhook(full, "poster"))
        player_id = cfg.get("player_id")
        roli = cfg.get("roli_verification") or ""
        sheet_id = cfg.get("sheet_id") or ""
        self.dlog(f"start: player_id={player_id} sheet_id={'set' if sheet_id else 'MISSING'} "
                  f"delay={cfg.get('delay_minutes')} test={bool(cfg.get('test_mode'))} "
                  f"webhook={'set' if cfg.get('webhook_url') else 'none'} "
                  f"roli={'set' if roli else 'MISSING'}")
        if not (player_id and sheet_id):
            self.log("missing player_id or sheet_id - start aborted")
            return
        exp = roli_verification_expiry(roli)
        if exp is None:
            self.log("warning: _RoliVerification unparseable - ads will likely be rejected")
        elif exp < time.time():
            self.log(f"warning: _RoliVerification EXPIRED "
                     f"({time.strftime('%Y-%m-%d', time.gmtime(exp))})")

        self.log("downloading sheet...")
        try:
            tsv = requests.get(
                f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=tsv",
                timeout=10)
            self.dlog(f"sheet HTTP {tsv.status_code}, {len(tsv.text)} chars")
            tsv.raise_for_status()
        except Exception as e:
            self.dlog(f"sheet download exception: {type(e).__name__}: {e}")
            self.log(f"sheet download failed: {e}")
            return
        trades = parse_trades(tsv.text)
        self.dlog(f"sheet parsed: {len(trades)} valid trade(s)")
        if not trades:
            self.log("no valid trades in sheet")
            return
        self.log(f"loaded {len(trades)} trade(s) from sheet")
        load_item_names_cache()
        ids = [i for t in trades for i in t["offering"] + t["asking_ids"]
               if str(i) != "__RANDOM__"]
        self.dlog(f"resolving {len(ids)} item name(s)")
        ok, failed = fetch_item_names(ids, self.log)
        self.dlog(f"item names: +{ok} cached, {failed} failed")
        if ok or failed:
            self.log(f"item names: +{ok} cached, {failed} failed")

        delay_minutes = max(15, int(cfg.get("delay_minutes") or 15))
        if cfg.get("test_mode"):
            self.log("TEST MODE - no real ads will be posted")
        self._stats["scans"] = 0
        idx = 0
        while not self._stop_event.is_set():
            self._stats["scans"] = self._stats.get("scans", 0) + 1
            trade = trades[idx % len(trades)]
            idx += 1
            self.log(f"ad {idx}/{len(trades)}: {trade['name']}")
            self._stats["activity"] = f"Posting ad {idx}/{len(trades)}: {trade['name']}"
            result = self._post_one(trade, cfg, player_id, roli)
            self.dlog(f"cycle {idx}: '{trade['name']}' -> {result}; "
                      f"sleeping {delay_minutes} min")
            self._stats["activity"] = (f"Waiting {delay_minutes} min until next post "
                                       f"({trade['name']} -> {result})")
            self.sleep(delay_minutes * 60)
            # re-read config each cycle so edits apply without restart
            cfg = self._cfg()
            full = core_config.ensure_ready()
            self._debug_cfg = full
            cfg = dict(cfg, webhook_url=core_config.shared_webhook(full, "poster"))
            player_id = cfg.get("player_id")
            roli = cfg.get("roli_verification") or ""
            delay_minutes = max(15, int(cfg.get("delay_minutes") or 15))
