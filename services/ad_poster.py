r"""Ad Poster service: the trade loop -> rotating Rolimons trade ads.

Trades come from the posting queues in data/config.json (built on the poster
tab); presets resolve against live inventory every cycle. Names cache shared
via rolimons_api, ring log via BaseService.
"""
import json
import math
import os
import random
import time
from collections import Counter
from contextlib import nullcontext
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import requests

import rolimons_api
from core import ad_valuation, config as core_config
from core import discord_connect, poster_loops, state
from rolimons_api import (fetch_item_names, load_item_names_cache,
                          post_trade_ad, roli_verification_expiry)
from services.base import BaseService


DAY_SECONDS = 24 * 3600
DAILY_CAP = 60  # display only: the "x / 60" the UI shows, not enforced here


def _daily_path():
    return state.store_path("poster_daily.json")


def _routility_daily_path():
    return state.store_path("poster_daily_routility.json")


def _load_stamps(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("stamps"), list):
            return [float(s) for s in data["stamps"]]
    except (OSError, ValueError, TypeError):
        pass
    return []


def _save_stamps(path, stamps):
    try:
        tmp = path + f".{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"stamps": stamps}, f)
        os.replace(tmp, path)
    except OSError:
        pass


def _state_path():
    return state.store_path("poster_state.json")


def _load_state():
    try:
        with open(_state_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _save_state(patch):
    d = _load_state()
    d.update(patch)
    try:
        tmp = _state_path() + f".{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, _state_path())
    except OSError:
        pass


def read_daily_count(now=None, *, provider="rolimons"):
    """Successful posts within the trailing 24 hours (rolling window)."""
    now = now if now is not None else time.time()
    path = _routility_daily_path() if provider == "routility" else _daily_path()
    return sum(1 for s in _load_stamps(path) if s > now - DAY_SECONDS)


def bump_daily_count(now=None, *, provider="rolimons"):
    """Record one successful post; returns the new trailing-24h total."""
    now = now if now is not None else time.time()
    path = _routility_daily_path() if provider == "routility" else _daily_path()
    stamps = [s for s in _load_stamps(path) if s > now - DAY_SECONDS]
    stamps.append(float(now))
    _save_stamps(path, stamps)
    return len(stamps)


def _safe_delay(cfg, provider="rolimons"):
    """Read the site's delay, using the old shared setting on legacy configs."""
    cfg = cfg or {}
    delay = cfg.get("delay_minutes")
    if provider == "routility":
        delay = cfg.get("routility_delay_minutes", delay)
    try:
        return max(15, int(delay))
    except (TypeError, ValueError, OverflowError):
        return 15


def _offer_rap(resolved, catalog):
    """Summed live RAP of resolved offering ids, or None when any id has no
    usable RAP (mirrors the UI: no RAP basis means no robux verdict)."""
    from core.catalog import catalog_entry
    total = 0
    for asset_id in resolved or []:
        rap = (catalog_entry(asset_id, catalog) or {}).get("rap") or 0
        if not math.isfinite(rap) or rap <= 0:
            return None
        total += rap
    return total if math.isfinite(total) else None


def visible_copies(collectibles, exclude_hold):
    """Raw collectible rows minus on-hold copies when excluding holds."""
    if not exclude_hold:
        return list(collectibles or [])
    return [c for c in collectibles or [] if not c.get("isOnHold")]


def build_preset_offering(kind, collectibles, catalog, exclude_hold):
    """Top-4 / random-4 offering from live inventory (concrete ids).

    Top 4 ranks copies by one effective score: positive value else RAP.
    Random 4 samples copies without replacement (a double pick needs 2+).
    """
    pool = visible_copies(collectibles, exclude_hold)
    if kind == "top4":
        from core.catalog import catalog_entry
        scored = []
        for row in pool:
            entry = catalog_entry(row.get("assetId"), catalog) or {}
            value = entry.get("value", 0)
            scored.append((value if value > 0 else entry.get("rap", 0),
                           row.get("assetId")))
        scored.sort(key=lambda t: t[0], reverse=True)
        return [int(a) for _, a in scored[:4]]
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
    """{entry_index: [missing fixed ids]} for OFFERED ids not in the inventory
    id set. Presets and __RANDOM__ slots never flag — and neither do
    asking_ids: requested items are things you ask FOR, normally not owned,
    so checking them only produces false "no longer in inventory" warnings."""
    inv = {str(i) for i in inventory_ids or []}
    out = {}
    for idx, entry in enumerate(loop or []):
        if not isinstance(entry, dict):
            continue
        if (entry.get("kind", "custom")) != "custom":
            continue
        fixed = [str(x) for x in entry.get("offering", []) if x != "__RANDOM__"]
        missing = sorted({i for i in fixed if i not in inv},
                         key=lambda x: (0, int(x)) if x.isdigit() else (1, x))
        if missing:
            out[idx] = missing
    return out


def send_to_discord(webhook_url, trade, success=True, player_id=None,
                    catalog=None, bot_token="", bot_channel="",
                    service=None, bundle_ids=()):
    """Post the ad-result card to the selected Discord channel. webhook_url is kept
    for signature compatibility and never used. Returns True on a delivered
    post; False (with a visible log line) on skip or failure."""
    if service is not None and service._stop_event.is_set():
        print("[poster] notification skipped - stopped")
        return False
    if not (bot_token and bot_channel):
        print("[poster] notification skipped - no Discord destination")
        return False
    try:
        import time as _t
        from core.catalog import catalog_entry, get_catalog
        from rolimons_api import TAG_NAMES
        from services.trade_alerter import render_trade_card
        cat = catalog if catalog is not None else get_catalog()

        def _mk(ids):
            out = []
            for i in ids:
                if not isinstance(i, int):
                    continue
                e = catalog_entry(i, cat)
                if e is None:
                    raise RuntimeError(f"catalog has no entry for item {i}")
                val = e["value"] if e["value"] > 0 else e["rap"]
                out.append({"id": i, "name": e["name"], "value": val,
                            "is_bundle": str(i) in bundle_ids,
                            "rap": e["rap"], "is_tag": False,
                            "is_projected": bool(e.get("projected"))})
            return out
        tag_items = [{"id": 0, "name": TAG_NAMES[t].title(), "value": 0,
                      "rap": 0, "is_tag": True, "is_projected": False}
                     for t in trade.get("asking_tags", []) if t in TAG_NAMES]
        _off = _mk(trade.get("offering") or trade.get("offering_ids", []))
        _req = _mk(trade.get("asking_ids", []) or trade.get("asking", []))
        if player_id:
            r = requests.get(f"https://users.roblox.com/v1/users/{player_id}",
                             timeout=8)
            r.raise_for_status()
            pname = r.json().get("name")
            if not pname:
                raise RuntimeError(f"username lookup failed for {player_id}")
        else:
            pname = "Your ad"
        pseudo = {"player_name": pname, "player_id": player_id or 0,
                  "timestamp": _t.time(),
                  "offer_items": _off, "request_items": _req + tag_items,
                  "offer_value": sum(i["value"] for i in _off),
                  "offer_rap": sum(i["rap"] for i in _off),
                  "offer_robux": trade.get("offer_robux") or 0,
                  "request_robux": trade.get("request_robux") or 0,
                  "request_value": sum(i["value"] for i in _req),
                  "request_rap": sum(i["rap"] for i in _req)}
        display = trade.get("display_value_basis")
        if display == "routility_value":
            from core.routility_aliases import get_prices
            prices = get_prices()
            estimates = {}
            for side in ("offer", "request"):
                shown = ad_valuation.price_trade(pseudo, display, prices, None, sides=(side,))
                estimates[side + "_display_value"] = shown[side + "_value"] if shown else None
            pseudo["pricing"] = estimates
        png = render_trade_card(pseudo)  # raises on missing art
        if not png:
            raise RuntimeError("ad card render produced no image")
        inner = [{"type": 12, "items":
                  [{"media": {"url": "attachment://ad.png"}}]}]
        if cash := ad_valuation.cash_caption(trade):
            inner.insert(0, {"type": 10, "content": cash})
        files = {"files[0]": ("ad.png", png, "image/png")}
        if success and player_id:
            from core.routility_ads import ORIGIN
            routility = trade.get("source") == "routility"
            inner.append({"type": 1, "components": [{
                "type": 2, "style": 5,
                "label": "RoUtility Trade Ads" if routility else "Your Trade Ads",
                "url": ORIGIN + "/trade-ads/mine" if routility else
                f"https://www.rolimons.com/player/{player_id}"}]})
        payload = {"flags": 32768,
                   "allowed_mentions": {"parse": []},
                   "components": [{"type": 17,
                                   "accent_color": 0x00C853 if success else 0xFF5252,
                                   "components": inner}]}
        from core import discord_bot
        boundary = (service._send_boundary() if service is not None
                    else nullcontext(True))
        with boundary as admitted:
            if not admitted:
                return False
            ok, status, _ = discord_bot.post(bot_token, bot_channel,
                                             payload, files)
        if not ok:
            print(f"[poster] notification post failed: HTTP {status}")
            return False
        return True
    except Exception as e:
        print(f"[poster] notification failed: {e}")
        return False


class AdPosterService(BaseService):
    NAME = "poster"

    def __init__(self):
        super().__init__()
        import threading
        self._inventory_lock = threading.Lock()
        self._catalog_lock = threading.Lock()
        self._inventory_sequence = 0
        self._inventory_snapshot = None

    def _begin_inventory_refresh(self):
        with self._inventory_lock:
            self._inventory_sequence += 1
            return self._inventory_sequence

    def _publish_inventory(self, copies, catalog, player_id, revision=None, warning=""):
        from core.inventory import enrich_inventory
        revision = self._begin_inventory_refresh() if revision is None else revision
        snapshot = {"revision": revision, "player_id": str(player_id), "warning": warning,
                    "cards": enrich_inventory(copies, catalog, {})}
        with self._inventory_lock:
            if self._inventory_snapshot and self._inventory_snapshot["revision"] > revision:
                return self._inventory_snapshot
            self._inventory_snapshot = snapshot  # atomic replacement, never mutate
            self._stats["inventory_revision"] = revision
            return snapshot

    def _cfg(self):
        return core_config.ensure_ready().get("poster", {})

    def status(self):
        """Read the rolling counts while idle as well as while posting."""
        out = super().status()
        out["daily_posted"] = read_daily_count()
        out["routility_daily_posted"] = read_daily_count(provider="routility")
        out["daily_cap"] = DAILY_CAP
        return out

    def _post_one(self, entry, cfg, player_id, roli, cookie, catalog,
                    label="Trade"):
        from core import routility_ads
        from core.inventory import InventoryError, PUBLIC_INVENTORY_WARNING
        from core.inventory import fetch_collectibles as fetch_inv
        entry = dict(entry)
        kind = entry.get("kind", "custom")
        cash_ad = ad_valuation.has_cash(entry)
        request_robux = entry.get("request_robux", 0)
        if not routility_ads.valid_robux_amount(request_robux):
            return "skip"
        if routility_ads.requires_routility(entry) and cfg.get("_provider") != "routility":
            return "skip"
        cash_only_offer = (cash_ad and kind == "custom" and not entry.get("offering")
                           and not entry.get("offer_robux") and entry.get("offer_usd"))
        name = label
        exclude_hold = cfg.get("exclude_hold", True)
        self.dlog(f"post_one '{name}': kind={kind} "
                  f"robux={entry.get('offer_robux', 0)} asking={entry.get('asking_ids')} "
                  f"tags={entry.get('asking_tags')}")
        if self._stop_event.is_set():
            self.log(f"skip '{name}' - stopped")
            return "skip"
        copies = []
        if not cash_only_offer:
            try:
                inventory_revision = self._begin_inventory_refresh()
                copies = fetch_inv(player_id, cookie)
            except InventoryError as e:
                self.log(f"skip '{name}' - {e}")
                return "skip"
            self._publish_inventory(copies, catalog, player_id, inventory_revision,
                                    warning="" if cookie else PUBLIC_INVENTORY_WARNING)
        raw = [{"assetId": int(c["asset_id"]), "isOnHold": c["is_on_hold"]}
               for c in copies if str(c.get("asset_id") or "").isdigit()]
        self.dlog(f"post_one '{name}': {len(raw)} collectible copies fetched")
        offer_robux = entry.get("offer_robux", 0) or 0
        # Random slots/presets roll blind; with robux on the trade, reroll a few
        # times toward RAP >= 2x robux so the 50% rule can actually be met.
        has_random = (kind == "random4" or
                      any(x == "__RANDOM__" for x in entry.get("offering") or []))
        resolved, resolved_rap = None, None
        for _ in range(8 if (offer_robux > 0 and has_random) else 1):
            cand = entry_offering(entry, raw, catalog, exclude_hold)
            if not cand:
                continue
            rap = _offer_rap(cand, catalog)
            if (resolved is None or
                    (rap is not None and rap > (resolved_rap or -1))):
                resolved, resolved_rap = cand, rap
            if resolved_rap is not None and resolved_rap >= offer_robux * 2:
                break
        if not resolved and not cash_only_offer:
            self.dlog(f"post_one '{name}': resolve FAILED "
                      f"(fixed item missing or empty pool)")
            self._log_once(f"resolve:{name}",
                           f"skip '{name}' - fixed item missing or empty pool")
            return "skip"
        self.dlog(f"post_one '{name}': resolved offering={resolved}")
        if offer_robux > 0:
            # Rolimons' own rule (also enforced in the UI for fixed trades):
            # Robux must be <= half the offered RAP. Presets/random slots skip
            # the UI check (RAP unknown until resolve time), so enforce it here
            # against live RAP instead of letting Rolimons reject every cycle.
            if resolved_rap is None:
                self._log_once(f"rap:{name}",
                               f"skip '{name}' - RAP unknown - "
                               "rule not verified")
                return "skip"
            if offer_robux > resolved_rap // 2:
                self._log_once(f"rap:{name}",
                               f"skip '{name}' - {offer_robux} Robux exceeds "
                               f"half the offered RAP ({resolved_rap})")
                return "skip"
        # Live edits publish mid-cycle: don't fire an ad the user just removed
        # from the loop while this cycle was resolving.
        try:
            latest = self._cfg()
            provider = cfg.get("_provider", "rolimons")
            if (latest.get(provider + "_enabled", True) is not True or
                    str(latest.get("player_id", player_id)) != str(player_id)):
                self._log_once(f"changed:{name}", f"skip '{name}' - provider or account changed")
                return "skip"
            current = poster_loops.read(latest)[provider]
        except Exception:
            self._log_once(f"settings:{name}", f"skip '{name}' - cannot verify current settings")
            return "skip"
        if entry not in current:
            self._log_once(f"removed:{name}",
                           f"skip '{name}' - trade was removed from the loop")
            return "skip"
        trade = {"name": name, "offering": resolved or [],
                 "offer_robux": offer_robux,
                 "asking_ids": entry.get("asking_ids", []),
                 "asking_tags": entry.get("asking_tags", [])}
        if cash_ad:
            trade.update({key: entry.get(key, 0) for key in ad_valuation.CASH_FIELDS})
        if request_robux:
            trade["request_robux"] = request_robux
        if cfg.get("_provider") == "routility":
            from core.catalog import catalog_bundles
            bundle_ids = catalog_bundles(catalog)
            trade_payload = trade
            if any(str(item) in bundle_ids for key in ("offering", "asking_ids") for item in trade[key]):
                try:
                    trade_payload = rolimons_api.trade_ad_payload_ids(
                        trade, bundle_ids, routility_ads.bundle_item_ids())
                except rolimons_api.UnmappedTradeAdBundle:
                    self._log_once(f"routility:{name}", "RoUtility bundle mapping unavailable")
                    return "skip"
            result, message, deadline = routility_ads.post_ad(
                trade_payload, player_id, cfg["_session"], self._send_boundary)
            self._routility_deadline = deadline
            self._routility_status = message
            if message:
                self._log_once(f"routility:{name}", message)
            if result == "posted":
                bump_daily_count(provider="routility")
                with self._lock:
                    self._stats["posted"] = self._stats.get("posted", 0) + 1
                self.log(f"posted '{name}' to RoUtility")
                self._notify_post(dict(trade, source="routility"), cfg, player_id, catalog, True, bundle_ids=bundle_ids)
            elif result == "failed":
                with self._lock:
                    self._stats["errors"] = self._stats.get("errors", 0) + 1
            return result
        # v2 takes canonical bundle IDs directly. A newly migrated bundle
        # can appear in authenticated inventory before the catalog refreshes.
        from core import catalog as _catalog
        bundle_ids = set(_catalog.catalog_bundles(catalog))
        selected = {str(i) for i in trade["offering"] + trade["asking_ids"]}
        known_assets = {str(c["asset_id"]) for c in copies if c.get("is_bundle") is False}
        known_bundles = {str(c["asset_id"]) for c in copies if c.get("is_bundle") is True}
        if any(i in getattr(catalog, "collisions", ()) or
               (i in known_assets and (i in bundle_ids or i in known_bundles)) or
               (i in known_bundles and i in catalog and i not in bundle_ids) for i in selected):
            self._log_once(f"item-type:{name}", f"skip '{name}' - ambiguous asset and bundle ID")
            return "skip"
        bundle_ids.update(known_bundles)
        if any(i not in catalog and i not in bundle_ids and i not in known_assets for i in selected):
            self._log_once(f"item-type:{name}", f"skip '{name}' - unknown item type")
            return "skip"
        with self._send_boundary() as admitted:
            if not admitted:
                self.log(f"skip '{name}' - stopped")
                return "skip"
            ok, msg = post_trade_ad(trade, player_id, roli, bundle_ids)
        self.dlog(f"post_one '{name}': createad ok={ok} msg={msg}")
        if ok:
            self.log(f"posted '{name}'")
        else:
            self._log_once(f"postfail:{name}", f"FAILED '{name}' - {msg}")
        with self._lock:
            self._stats["posted" if ok else "errors"] = \
                self._stats.get("posted" if ok else "errors", 0) + 1
        if ok:
            self._stats["daily_posted"] = bump_daily_count()
        self._notify_post(trade, cfg, player_id, catalog, ok, bundle_ids=bundle_ids)
        return "posted" if ok else "failed"

    def _notify_post(self, trade, cfg, player_id, catalog, ok, *, bundle_ids=()):
        name = trade["name"]
        # notification config: fresh read through the config helper - the file
        # may have been edited since this cycle resolved, and a bare open()
        # leaves a handle behind
        # notification outcome never changes the ad's own result/count and a
        # failed notification must never repost an ad that already went live
        try:
            _full = core_config.ensure_ready()
        except Exception:
            _full = {}
        if (_full or {}).get("trade_alerts", {}).get("display_value_basis") == "routility_value":
            trade = dict(trade, display_value_basis="routility_value")
        try:
            token, channel = discord_connect.resolve(
                "poster", (_full or {}).get("app", {}).get("bot_token") or "",
                cfg.get("channel_id") or "")
            notified = send_to_discord(
                "", trade, success=ok, player_id=player_id,
                bot_token=token, bot_channel=channel,
                catalog=catalog, service=self, bundle_ids=bundle_ids)
        except Exception as e:
            notified = False
            self.log(f"notification for '{name}' raised: {e}")
        if not notified:
            self.log(f"notification for '{name}' skipped/failed "
                     f"(the ad itself {'posted' if ok else 'failed'})")

    def _log_once(self, key, msg):
        # A trade that keeps failing the same way used to log every cycle;
        # log once per (key, message) until the reason changes.
        last = getattr(self, "_last_log", None)
        if last is None:
            last = self._last_log = {}
        if last.get(key) != msg:
            last[key] = msg
            self.log(msg)

    def _attempt_post(self, trade, cfg, player_id, roli, cookie, label):
        """One request per site at a time; its own completion starts its timer."""
        from core.catalog import get_catalog
        provider = cfg['_provider']
        if self._stop_event.is_set():
            return 'skip', 0
        if provider == 'routility':
            self._routility_deadline = 0
        try:
            # Both posts need the same catalog; coalesce its cache refresh,
            # then release the lock before either site's inventory/post call.
            with self._catalog_lock:
                catalog = get_catalog()
            result = self._post_one(trade, cfg, player_id, roli, cookie,
                                    catalog, label=label)
        except Exception as exc:
            result = 'failed'
            self.log(f'{label} could not post to {provider} ({type(exc).__name__})')
            if provider == 'routility':
                self._routility_status = 'RoUtility reconnecting'
            with self._lock:
                self._stats['errors'] = self._stats.get('errors', 0) + 1
        deadline = (self._routility_deadline if result == 'cooldown' else
                    time.time() + _safe_delay(cfg, provider) * 60)
        return result, deadline

    def run(self):
        from core import routility_ads
        posted_by_provider = dict.fromkeys(poster_loops.PROVIDERS, 0)
        self._stats["posted_by_provider"] = posted_by_provider
        self._stats["provider_timers"] = {}
        self._stats.pop("posting_provider", None)
        cfg = self._cfg()
        full = core_config.ensure_ready()
        self._debug_cfg = full
        player_id = cfg.get("player_id")
        roli = cfg.get("roli_verification") or ""
        cookie = cfg.get("roblox_cookie") or ""
        self.dlog(f"start: player_id={player_id} "
                  f"rolimons_delay={_safe_delay(cfg)} "
                  f"routility_delay={_safe_delay(cfg, 'routility')} "
                  f"roli={'set' if roli else 'MISSING'} "
                  f"exclude_hold={cfg.get('exclude_hold', True)}")
        loops = poster_loops.read(cfg)
        trades = [trade for loop in loops.values() for trade in loop]
        if not trades:
            self.log("trade loop is empty - build one on the poster tab")
            return
        if not player_id:
            self.log("missing player_id - start aborted")
            return
        self.log(f"loaded {len(trades)} trade(s) across both loops")
        self._stats["loop_size"] = len(trades)
        load_item_names_cache()
        ids = []
        for t in trades:
            ids += [i for i in t.get("offering", []) + t.get("asking_ids", [])
                    if str(i) != "__RANDOM__"]
        self.dlog(f"resolving {len(ids)} item name(s)")
        ok, failed = fetch_item_names(ids, self.log)
        self.dlog(f"item names: +{ok} cached, {failed} failed")
        if ok or failed:
            self.log(f"item names: +{ok} cached, {failed} failed")
        signatures = {site: poster_loops.signature(loop) for site, loop in loops.items()}
        self._stats["scans"] = 0
        self._stats["daily_posted"] = read_daily_count()
        positions = dict.fromkeys(loops, 0)
        # a stop mid-wait keeps its absolute deadline: restarting before it
        # finishes the remaining wait, restarting after it posts at once
        saved = _load_state()
        saved_signatures = saved.get("loop_signatures")
        if not isinstance(saved_signatures, dict):
            legacy = [t for t in cfg.get("trade_loop", []) or [] if isinstance(t, dict)]
            legacy_sig = poster_loops.signature(legacy)
            saved_signatures = (signatures if "trade_loops" not in cfg and legacy_sig is not None
                                and saved.get("loop_signature") == legacy_sig else {})
        for site, signature in signatures.items():
            position = saved.get(site + "_position")
            if signature is not None and saved_signatures.get(site) == signature and type(position) is int and position >= 0:
                positions[site] = position
        due = {"rolimons": float(saved.get("next_post_at") or 0),
               "routility": float(saved.get("routility_next_post_at") or 0)}
        self._routility_status = ""
        checked_roli = None
        pending = {}
        try:
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix='poster') as workers:
                while pending or not self._stop_event.is_set():
                    for site, (future, signature) in list(pending.items()):
                        if not future.done():
                            continue
                        del pending[site]
                        result, deadline = future.result()
                        # Stop before admission consumes neither a turn nor a timer.
                        if result == 'skip' and self._stop_event.is_set():
                            continue
                        if result == 'posted':
                            posted_by_provider = {**posted_by_provider, site: posted_by_provider[site] + 1}
                            self._stats['posted_by_provider'] = posted_by_provider
                        if result != 'cooldown' and signature == signatures[site]:
                            positions[site] += 1
                        due[site] = deadline
                        _save_state({'next_post_at': due['rolimons'],
                                     'routility_next_post_at': due['routility'],
                                     'loop_signatures': signatures,
                                     **{name + '_position': pos for name, pos in positions.items()}})
                    self._stats['posting_providers'] = list(pending)
                    self._stats.pop('posting_provider', None)
                    if self._stop_event.is_set():
                        if pending:
                            wait([job[0] for job in pending.values()], timeout=.1,
                                 return_when=FIRST_COMPLETED)
                        continue
                    active = []
                    if cfg.get('rolimons_enabled', True) and loops['rolimons']:
                        active.append('rolimons')
                        if roli != checked_roli:
                            checked_roli = roli
                            exp = roli_verification_expiry(roli)
                            if exp is None:
                                self.log('warning: _RoliVerification unparseable - ads will likely be rejected')
                            elif exp < time.time():
                                self.log(f"warning: _RoliVerification EXPIRED ({time.strftime('%Y-%m-%d', time.gmtime(exp))})")
                    routility_has_work = cfg.get('routility_enabled', True) and bool(loops['routility'])
                    session = (routility_ads.load_session(cfg.get('routility_manual_session'))
                               if routility_has_work else {})
                    if session:
                        active.append('routility')
                    timers = {site: due[site] for site in active}
                    if routility_has_work and not session:
                        timers['routility'] = None
                    self._stats['provider_timers'] = timers
                    self._stats['provider_status'] = (self._routility_status if session else
                        'RoUtility sign-in needed' if routility_has_work else '')
                    for site in sorted(active, key=due.get):
                        if site in pending or due[site] > time.time():
                            continue
                        position = positions[site] % len(loops[site])
                        future = workers.submit(self._attempt_post, loops[site][position],
                            dict(cfg, _provider=site, _session=session), player_id, roli, cookie,
                            f'Trade {position + 1}')
                        pending[site] = (future, signatures[site])
                        self._stats['scans'] += 1
                    self._stats['posting_providers'] = list(pending)
                    waiting = [site for site in active if site not in pending]
                    provider = min(waiting, key=due.get) if waiting else None
                    if pending:
                        self._stats.pop('next_post_at', None)
                        self._stats.pop('next_post_provider', None)
                        self._stats['activity'] = 'Posting to ' + ' and '.join(poster_loops.PROVIDERS[site] for site in pending)
                        wait([job[0] for job in pending.values()], timeout=.1,
                             return_when=FIRST_COMPLETED)
                    else:
                        if provider:
                            self._stats['next_post_at'] = due[provider]
                            self._stats['next_post_provider'] = poster_loops.PROVIDERS[provider]
                            self._stats['activity'] = 'Waiting until next post'
                        else:
                            self._stats.pop('next_post_at', None)
                            self._stats.pop('next_post_provider', None)
                            self._stats['activity'] = ('Waiting for a posting destination' if any(loops.values()) else
                                                       'Loop emptied - waiting for trades')
                        self.sleep(min(5, max(0, due[provider] - time.time())) if provider else 5)
                    # re-read config each cycle so edits apply without restart
                    try:
                        cfg = self._cfg()
                        full = core_config.ensure_ready()
                        self._debug_cfg = full
                    except Exception as e:
                        self.log(f"config re-read failed ({e}) - keeping last good values")
                    player_id = cfg.get("player_id")
                    had_trades = any(loops.values())
                    loops = poster_loops.read(cfg)
                    trades = [trade for loop in loops.values() for trade in loop]
                    if had_trades and not trades:
                        self.log("trade loop emptied - parked until trades are published")
                    elif trades and not had_trades:
                        self.log(f"loop refilled - resuming with {len(trades)} trade(s)")
                    self._stats["loop_size"] = len(trades)
                    roli = cfg.get("roli_verification") or ""
                    cookie = cfg.get("roblox_cookie") or ""
                    # loop changed mid-run (user loaded a new one)? refresh the name
                    # cache so Discord embeds show names, not raw numeric ids
                    updated = {site: poster_loops.signature(loop) for site, loop in loops.items()}
                    if updated != signatures:
                        for site in loops:
                            if updated[site] != signatures[site]:
                                positions[site] = 0
                        signatures = updated
                        ids = []
                        for t in trades:
                            ids += [i for i in t.get("offering", []) + t.get("asking_ids", [])
                                    if str(i) != "__RANDOM__"]
                        if ids:
                            ok, failed = fetch_item_names(ids, self.log)
                            if ok or failed:
                                self.log(f"item names: +{ok} cached, {failed} failed")
        finally:
            self._stats.pop('posting_provider', None)
            self._stats.pop('posting_providers', None)
            self._stats['provider_timers'] = {site: due[site] for site in due
                if site in self._stats.get('provider_timers', {})}
