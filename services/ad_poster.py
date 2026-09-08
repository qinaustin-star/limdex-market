r"""Ad Poster service: Google Sheet trades -> rotating Rolimons trade ads.

Port of Trade Ad Poster.py as a service thread (config from data/config.json,
names cache shared via rolimons_api, ring log via BaseService).
"""
import csv
import datetime
import json
import os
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


def _daily_path():
    return state.store_path("poster_daily.json")


def read_daily_count(today=None):
    """Successful posts so far today (date-keyed; rolls over at midnight)."""
    today = today or datetime.date.today().isoformat()
    try:
        with open(_daily_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("date") == today:
            return int(data.get("count") or 0)
    except (OSError, ValueError, TypeError):
        pass
    return 0


def bump_daily_count(today=None):
    """Increment today's count atomically; returns the new total."""
    today = today or datetime.date.today().isoformat()
    path = _daily_path()
    count = 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("date") == today:
            count = int(data.get("count") or 0)
    except (OSError, ValueError, TypeError):
        pass
    count += 1
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"date": today, "count": count}, f)
        os.replace(tmp, path)
    except OSError:
        pass
    return count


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


def resolve_offer_items(offer_items, collectibles, allow_hold=False):
    """Validate fixed items; fill __RANDOM__ slots.

    Returns resolved id list, or None when a fixed item lacks copies.
    With allow_hold=False (default) only off-hold copies count; with True
    on-hold copies count too (custom fixed picks).
    """
    counts = Counter()
    for item in collectibles:
        if item.get("isOnHold") and not allow_hold:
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


def visible_copies(collectibles, exclude_hold):
    """Raw collectible rows minus on-hold copies when excluding holds."""
    if not exclude_hold:
        return list(collectibles or [])
    return [c for c in collectibles or [] if not c.get("isOnHold")]


def build_preset_offering(kind, collectibles, catalog, exclude_hold):
    """Top-4 / random-4 offering from live inventory (concrete ids).

    Top 4 ranks copies by (value, rap) desc — RAP breaks value ties.
    Random 4 samples copies without replacement (a double pick needs 2+).
    """
    pool = visible_copies(collectibles, exclude_hold)
    if kind == "top4":
        from core.catalog import catalog_entry
        scored = []
        for row in pool:
            entry = catalog_entry(row.get("assetId"), catalog) or {}
            scored.append((entry.get("value", 0), entry.get("rap", 0),
                           row.get("assetId")))
        scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return [int(a) for _, _, a in scored[:4]]
    if kind == "random4":
        bag = [row.get("assetId") for row in pool]
        random.shuffle(bag)
        return [int(a) for a in bag[:4]]
    raise ValueError(f"unknown preset {kind!r}")


def resolve_custom_offering(offering, collectibles, exclude_hold):
    """Custom slots: fixed ids bypass the hold check; __RANDOM__ slots pull
    from the hold-filtered pool, preserving slot order. None when a fixed
    item lacks copies at all."""
    counts_all = Counter(c.get("assetId") for c in collectibles or [])
    need = Counter(x for x in offering or [] if x != "__RANDOM__")
    for asset_id, count in need.items():
        if counts_all.get(asset_id, 0) < count:
            return None
    pool, consumed = [], Counter()
    for row in visible_copies(collectibles, exclude_hold):
        asset_id = row.get("assetId")
        if consumed[asset_id] < counts_all[asset_id] - need.get(asset_id, 0):
            pool.append(asset_id)
            consumed[asset_id] += 1
    random.shuffle(pool)
    out = []
    for item in offering or []:
        if item == "__RANDOM__":
            if pool:
                out.append(pool.pop())
        else:
            out.append(item)
    return out


def entry_offering(entry, collectibles, catalog, exclude_hold):
    """Trade-loop entry -> final offering ids (presets built live)."""
    kind = (entry or {}).get("kind", "custom")
    if kind in ("top4", "random4"):
        return build_preset_offering(kind, collectibles, catalog, exclude_hold)
    return resolve_custom_offering((entry or {}).get("offering", []),
                                   collectibles, exclude_hold)


def loop_missing_ids(loop, inventory_ids):
    """{entry_index: [missing fixed ids]} for fixed offering/asking ids not
    in the inventory id set. Presets and __RANDOM__ slots never flag."""
    inv = {str(i) for i in inventory_ids or []}
    out = {}
    for idx, entry in enumerate(loop or []):
        if not isinstance(entry, dict):
            continue
        if (entry.get("kind", "custom")) != "custom":
            continue
        fixed = [str(x) for x in entry.get("offering", []) if x != "__RANDOM__"]
        fixed += [str(x) for x in entry.get("asking_ids", [])]
        missing = sorted({i for i in fixed if i not in inv},
                         key=lambda x: (0, int(x)) if x.isdigit() else (1, x))
        if missing:
            out[idx] = missing
    return out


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

    def _post_one(self, entry, cfg, player_id, roli, cookie, catalog,
                    label="Trade"):
        from core.inventory import InventoryError
        from core.inventory import fetch_collectibles as fetch_inv
        entry = dict(entry)
        kind = entry.get("kind", "custom")
        name = label
        exclude_hold = cfg.get("exclude_hold", True)
        self.dlog(f"post_one '{name}': kind={kind} "
                  f"robux={entry.get('offer_robux', 0)} asking={entry.get('asking_ids')} "
                  f"tags={entry.get('asking_tags')}")
        try:
            copies = fetch_inv(player_id, cookie)
        except InventoryError as e:
            self.log(f"skip '{name}' - {e}")
            return "skip"
        raw = [{"assetId": int(c["asset_id"]), "isOnHold": c["is_on_hold"]}
               for c in copies if str(c.get("asset_id") or "").isdigit()]
        self.dlog(f"post_one '{name}': {len(raw)} collectible copies fetched")
        resolved = entry_offering(entry, raw, catalog, exclude_hold)
        if not resolved:
            self.dlog(f"post_one '{name}': resolve FAILED "
                      f"(fixed item missing or empty pool)")
            self.log(f"skip '{name}' - fixed item missing or empty pool")
            return "skip"
        self.dlog(f"post_one '{name}': resolved offering={resolved}")
        trade = {"name": name, "offering": resolved,
                 "offer_robux": entry.get("offer_robux", 0),
                 "asking_ids": entry.get("asking_ids", []),
                 "asking_tags": entry.get("asking_tags", [])}
        webhook = cfg.get("webhook_url") if cfg.get("use_webhook") else None
        ok, msg = post_trade_ad(trade, player_id, roli)
        self.dlog(f"post_one '{name}': createad ok={ok} msg={msg}")
        self.log(f"{'posted' if ok else 'FAILED'} '{name}'{'' if ok else ' - ' + msg}")
        self._stats["posted" if ok else "errors"] = \
            self._stats.get("posted" if ok else "errors", 0) + 1
        if ok:
            self._stats["daily_posted"] = bump_daily_count()
        send_to_discord(webhook, trade, success=ok)
        self.dlog(f"post_one '{name}': result webhook "
                  f"{'sent' if webhook else 'skipped (no webhook)'}")
        return "posted" if ok else "failed"

    def run(self):
        from core.catalog import get_catalog
        cfg = self._cfg()
        from core import config as core_config
        full = core_config.ensure_ready()
        self._debug_cfg = full
        cfg = dict(cfg, webhook_url=core_config.shared_webhook(full, "poster"))
        player_id = cfg.get("player_id")
        roli = cfg.get("roli_verification") or ""
        cookie = cfg.get("roblox_cookie") or ""
        self.dlog(f"start: player_id={player_id} "
                  f"delay={cfg.get('delay_minutes')} "
                  f"webhook={'set' if cfg.get('webhook_url') else 'none'} "
                  f"roli={'set' if roli else 'MISSING'} "
                  f"exclude_hold={cfg.get('exclude_hold', True)}")
        if not player_id:
            self.log("missing player_id - start aborted")
            return
        exp = roli_verification_expiry(roli)
        if exp is None:
            self.log("warning: _RoliVerification unparseable - ads will likely be rejected")
        elif exp < time.time():
            self.log(f"warning: _RoliVerification EXPIRED "
                     f"({time.strftime('%Y-%m-%d', time.gmtime(exp))})")

        loop = [t for t in cfg.get("trade_loop", []) or [] if isinstance(t, dict)]
        if not loop:
            self.log("trade loop is empty - build one on the poster tab")
            return
        self.log(f"loaded {len(loop)} trade(s) from the loop")
        load_item_names_cache()
        ids = []
        for t in loop:
            ids += [i for i in t.get("offering", []) + t.get("asking_ids", [])
                    if str(i) != "__RANDOM__"]
        self.dlog(f"resolving {len(ids)} item name(s)")
        ok, failed = fetch_item_names(ids, self.log)
        self.dlog(f"item names: +{ok} cached, {failed} failed")
        if ok or failed:
            self.log(f"item names: +{ok} cached, {failed} failed")

        delay_minutes = max(15, int(cfg.get("delay_minutes") or 15))
        self._stats["scans"] = 0
        self._stats["daily_posted"] = read_daily_count()
        idx = 0
        while not self._stop_event.is_set():
            self._stats["scans"] = self._stats.get("scans", 0) + 1
            trade = loop[idx % len(loop)]
            idx += 1
            name = f"Trade {(idx - 1) % len(loop) + 1}"
            self.log(f"ad {idx}/{len(loop)}: {name}")
            self._stats["activity"] = f"Posting ad {idx}/{len(loop)}: {name}"
            result = self._post_one(trade, cfg, player_id, roli, cookie,
                                    get_catalog(), label=name)
            self.dlog(f"cycle {idx}: '{name}' -> {result}; "
                      f"sleeping {delay_minutes} min")
            self._stats["activity"] = (f"Waiting {delay_minutes} min until next post "
                                       f"({name} -> {result})")
            self._stats["next_post_at"] = time.time() + delay_minutes * 60
            last_min = None
            while not self._stop_event.is_set():
                remaining = max(0.0, self._stats["next_post_at"] - time.time())
                if remaining <= 0:
                    break
                self.sleep(min(60, remaining))
                remaining = max(0.0, self._stats["next_post_at"] - time.time())
                if remaining <= 0:
                    break
                mins = max(1, int((remaining + 59) // 60))
                if mins != last_min:
                    last_min = mins
                    self.log(f"next ad in ~{mins} min")
            self._stats.pop("next_post_at", None)
            # re-read config each cycle so edits apply without restart
            cfg = self._cfg()
            full = core_config.ensure_ready()
            self._debug_cfg = full
            cfg = dict(cfg, webhook_url=core_config.shared_webhook(full, "poster"))
            player_id = cfg.get("player_id")
            cookie = cfg.get("roblox_cookie") or ""
            loop = [t for t in cfg.get("trade_loop", []) or [] if isinstance(t, dict)]
            if not loop:
                self.log("trade loop is empty - stopping")
                return
            roli = cfg.get("roli_verification") or ""
            cookie = cfg.get("roblox_cookie") or ""
            delay_minutes = max(15, int(cfg.get("delay_minutes") or 15))
