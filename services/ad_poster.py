r"""Ad Poster service: the trade loop -> rotating Rolimons trade ads.

Trades come from poster.trade_loop in data/config.json (built on the poster
tab); presets resolve against live inventory every cycle. Names cache shared
via rolimons_api, ring log via BaseService.
"""
import json
import os
import random
import time
from collections import Counter

import requests

from core import state
from rolimons_api import (fetch_item_names, get_item_name, load_item_names_cache,
                          post_trade_ad, roli_verification_expiry, tag_names)
from services.base import BaseService


DAY_SECONDS = 24 * 3600
DAILY_CAP = 60  # display only: the "x / 60" the UI shows, not enforced here


def _daily_path():
    return state.store_path("poster_daily.json")


def _load_stamps():
    try:
        with open(_daily_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("stamps"), list):
            return [float(s) for s in data["stamps"]]
    except (OSError, ValueError, TypeError):
        pass
    return []


def _save_stamps(stamps):
    try:
        tmp = _daily_path() + f".{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"stamps": stamps}, f)
        os.replace(tmp, _daily_path())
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


def read_daily_count(now=None):
    """Successful posts within the trailing 24 hours (rolling window)."""
    now = now if now is not None else time.time()
    return sum(1 for s in _load_stamps() if s > now - DAY_SECONDS)


def bump_daily_count(now=None):
    """Record one successful post; returns the new trailing-24h total."""
    now = now if now is not None else time.time()
    stamps = [s for s in _load_stamps() if s > now - DAY_SECONDS]
    stamps.append(float(now))
    _save_stamps(stamps)
    return len(stamps)


def _safe_delay(cfg):
    """delay_minutes as int, floored at 15. A hand-edited garbage value must
    never crash the loop mid-run - fall back to 15 and say so."""
    try:
        return max(15, int((cfg or {}).get("delay_minutes") or 15))
    except (TypeError, ValueError):
        return 15


def _offer_rap(resolved, catalog):
    """Summed live RAP of resolved offering ids, or None when any id has no
    usable RAP (mirrors the UI: no RAP basis means no robux verdict)."""
    from core.catalog import catalog_entry
    total = 0
    for asset_id in resolved or []:
        rap = (catalog_entry(asset_id, catalog) or {}).get("rap") or 0
        if not rap:
            return None
        total += rap
    return total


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


def _fmt_val(v):
    if not v:
        return ""
    if v >= 1000000:
        return f"{v/1000000:.1f}m"
    if v >= 1000:
        return f"{v/1000:.1f}k"
    return str(v)


def _describe(trade, catalog=None):
    def _labeled(item_id):
        name = get_item_name(item_id)
        if catalog:
            from core.catalog import catalog_entry
            entry = catalog_entry(item_id, catalog) or {}
            val = entry.get("value") or entry.get("rap") or 0
            if val:
                return f"{name} ({_fmt_val(val)})"
        return name
    offering = [_labeled(x) for x in trade["offering"]]
    if trade.get("offer_robux", 0) > 0:
        offering.append(f"{trade['offer_robux']} Robux")
    asking = [get_item_name(x) for x in trade["asking_ids"]] + tag_names(trade["asking_tags"])
    return (", ".join(offering) or "None"), (", ".join(asking) or "None")


def send_to_discord(webhook_url, trade, success=True, player_id=None,
                    catalog=None, bot_token="", bot_channel=""):
    if not webhook_url and not bot_channel:
        return
    from datetime import datetime, timezone
    offering, asking = _describe(trade, catalog)
    embed = {
        "title": f"{'Posted' if success else 'Failed'}: {trade['name']}",
        "color": 0x00FF00 if success else 0xFF0000,
        "fields": [{"name": "Offering", "value": offering, "inline": True},
                   {"name": "Asking", "value": asking, "inline": True}],
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "footer": {"text": "Rolimons App - Ad Poster"},
    }
    if trade.get("offer_robux"):
        embed["footer"]["text"] += \
            f" - +{int(trade['offer_robux']):,} Robux offered"
    try:
        from core import thumbs as _thumbs
        head = _thumbs.fetch_thumbnails(
            [i for i in trade.get("offering", []) if isinstance(i, int)][:1])
        if head:
            embed["thumbnail"] = {"url": next(iter(head.values()))}
    except Exception:
        pass
    if bot_channel:
        try:
            import time as _t
            from services.trade_alerter import render_trade_card
            _det = {}
            try:
                from rolimons_api import get_item_details as _gd
                _det = _gd() or {}
            except Exception:
                pass
            def _mk(ids):
                out = []
                for i in ids:
                    if not isinstance(i, int):
                        continue
                    d = _det.get(str(i), [])
                    v = d[3] if len(d) > 3 and (d[3] or 0) > 0 else                         (d[2] if len(d) > 2 else 0)
                    out.append({"id": i, "name": d[0] if d else str(i),
                                "value": v, "rap": v, "is_tag": False,
                                "is_projected": False})
                return out
            tag_items = [{"id": 0, "name": t, "value": 0, "rap": 0,
                          "is_tag": True, "is_projected": False}
                         for t in trade.get("asking_tags", [])]
            _off = _mk(trade.get("offering") or trade.get("offering_ids", []))
            _req = _mk(trade.get("asking_ids", []) or trade.get("asking", []))
            _ov = sum(i["value"] for i in _off)
            _rv = sum(i["value"] for i in _req)
            try:
                pname = requests.get(
                    f"https://users.roblox.com/v1/users/{player_id}",
                    timeout=8).json().get("name") or "Your ad"
            except Exception:
                pname = "Your ad"
            pseudo = {"player_name": pname, "player_id": player_id or 0,
                      "timestamp": _t.time(),
                      "offer_items": _off, "request_items": _req + tag_items,
                      "offer_value": _ov, "offer_rap": _ov,
                      "offer_robux": trade.get("offer_robux") or 0,
                      "request_value": _rv, "request_rap": _rv}
            png = render_trade_card(pseudo)
            inner = []
            files = None
            if png:
                inner.append({"type": 12, "items":
                              [{"media": {"url": "attachment://ad.png"}}]})
                files = {"files[0]": ("ad.png", png, "image/png")}
            if success and player_id:
                inner.append({"type": 1, "components": [{
                    "type": 2, "style": 5, "label": "Your Trade Ads",
                    "url": f"https://www.rolimons.com/player/{player_id}"}]})
            payload = {"flags": 32768,
                       "components": [{"type": 17,
                                       "accent_color": 0x00C853 if success else 0xFF5252,
                                       "components": inner}]}
            from core import discord_bot
            discord_bot.post(bot_token, bot_channel, payload, files)
        except Exception as e:
            from core import debug as _debug
            _debug.dlog("poster", f"bot post failed: {e}")
        return
    payload = {"embeds": [embed], "username": "Rolimons Ad Poster"}
    if success and player_id:
        payload["components"] = [{"type": 1, "components": [{
            "type": 2, "style": 5, "label": "Your Trade Ads",
            "url": f"https://www.rolimons.com/player/{player_id}"}]}]
    try:
        requests.post(webhook_url, json=payload, timeout=5)
    except Exception as e:
        from core import debug as _debug
        _debug.dlog("poster", f"result webhook failed: {e}")


class AdPosterService(BaseService):
    NAME = "poster"

    def _cfg(self):
        from core import config as core_config
        return core_config.ensure_ready().get("poster", {})

    def status(self):
        """Same as base, but read the rolling count from disk while stopped so
        the UI shows real usage before the first Start of a session."""
        out = super().status()
        if not out["running"]:
            out["daily_posted"] = read_daily_count()
        out["daily_cap"] = DAILY_CAP
        return out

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
        if not resolved:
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
            if resolved_rap is not None and offer_robux > resolved_rap // 2:
                self._log_once(f"rap:{name}",
                               f"skip '{name}' - {offer_robux} Robux exceeds "
                               f"half the offered RAP ({resolved_rap})")
                return "skip"
        # Live edits publish mid-cycle: don't fire an ad the user just removed
        # from the loop while this cycle was resolving.
        try:
            current = [t for t in self._cfg().get("trade_loop", [])
                       if isinstance(t, dict)]
        except Exception:
            current = None
        if current is not None and entry not in current:
            self._log_once(f"removed:{name}",
                           f"skip '{name}' - trade was removed from the loop")
            return "skip"
        trade = {"name": name, "offering": resolved,
                 "offer_robux": offer_robux,
                 "asking_ids": entry.get("asking_ids", []),
                 "asking_tags": entry.get("asking_tags", [])}
        webhook = cfg.get("webhook_url") if cfg.get("use_webhook") else None
        ok, msg = post_trade_ad(trade, player_id, roli)
        self.dlog(f"post_one '{name}': createad ok={ok} msg={msg}")
        if ok:
            self.log(f"posted '{name}'")
        else:
            self._log_once(f"postfail:{name}", f"FAILED '{name}' - {msg}")
        self._stats["posted" if ok else "errors"] = \
            self._stats.get("posted" if ok else "errors", 0) + 1
        if ok:
            self._stats["daily_posted"] = bump_daily_count()
        _full = None
        try:
            _full = json.load(open(state.store_path("config.json"),
                                   encoding="utf-8"))
        except Exception:
            pass
        send_to_discord(webhook, trade, success=ok, player_id=player_id,
                            bot_token=(_full or {}).get("app", {}).get("bot_token"),
                            bot_channel=cfg.get("channel_id") or
                                (_full or {}).get("app", {}).get("bot_channel_id"),
                        catalog=catalog)
        self.dlog(f"post_one '{name}': result webhook "
                  f"{'sent' if webhook else 'skipped (no webhook)'}")
        return "posted" if ok else "failed"

    def _log_once(self, key, msg):
        # A trade that keeps failing the same way used to log every cycle;
        # log once per (key, message) until the reason changes.
        last = getattr(self, "_last_log", None)
        if last is None:
            last = self._last_log = {}
        if last.get(key) != msg:
            last[key] = msg
            self.log(msg)

    def _sleep_until(self, ts):
        last_min = None
        while not self._stop_event.is_set():
            remaining = ts - time.time()
            if remaining <= 0:
                return
            self.sleep(min(60, remaining))
            remaining = ts - time.time()
            if remaining <= 0:
                return
            mins = max(1, int((remaining + 59) // 60))
            if mins != last_min:
                last_min = mins
                self.log(f"next ad in ~{mins} min")

    def run(self):
        from core.catalog import get_catalog
        cfg = self._cfg()
        from core import config as core_config
        full = core_config.ensure_ready()
        self._debug_cfg = full
        cfg = dict(cfg, webhook_url=core_config.shared_webhook(full, "poster"),
               bot_token=full.get("app", {}).get("bot_token") or "",
               bot_channel=(cfg.get("channel_id")
                            or full.get("app", {}).get("bot_channel_id") or ""))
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
        self._stats["loop_size"] = len(loop)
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
        try:
            names_sig = json.dumps(loop, sort_keys=True)
        except (TypeError, ValueError):
            names_sig = None

        delay_minutes = _safe_delay(cfg)
        self._stats["scans"] = 0
        self._stats["daily_posted"] = read_daily_count()
        idx = 0
        # a stop mid-wait keeps its absolute deadline: restarting before it
        # finishes the remaining wait, restarting after it posts at once
        resume_at = float(_load_state().get("next_post_at") or 0)
        while not self._stop_event.is_set():
            if resume_at > time.time():
                self._stats["activity"] = "Resuming previous wait"
                self._stats["next_post_at"] = resume_at
                self._sleep_until(resume_at)
                self._stats.pop("next_post_at", None)
                if not self._stop_event.is_set():
                    _save_state({"next_post_at": 0})
            resume_at = 0
            if self._stop_event.is_set():
                break
            self._stats["scans"] = self._stats.get("scans", 0) + 1
            trade = loop[idx % len(loop)]
            idx += 1
            name = f"Trade {(idx - 1) % len(loop) + 1}"
            self.log(f"ad {idx}/{len(loop)}: {name}")
            self._stats["activity"] = f"Posting ad {idx}/{len(loop)}: {name}"
            try:
                result = self._post_one(trade, cfg, player_id, roli, cookie,
                                        get_catalog(), label=name)
            except Exception as e:
                # one bad cycle (network blip, unparseable reply) must not end
                # the service: log it and sleep out the delay like a failure
                self.log(f"'{name}' errored ({e}) - retrying next cycle")
                result = "failed"
                self._stats["errors"] = self._stats.get("errors", 0) + 1
            self.dlog(f"cycle {idx}: '{name}' -> {result}; "
                      f"sleeping {delay_minutes} min")
            self._stats["activity"] = (f"Waiting {delay_minutes} min until next post "
                                       f"({name} -> {result})")
            self._stats["next_post_at"] = time.time() + delay_minutes * 60
            _save_state({"next_post_at": self._stats["next_post_at"]})
            self._sleep_until(self._stats["next_post_at"])
            self._stats.pop("next_post_at", None)
            if not self._stop_event.is_set():
                _save_state({"next_post_at": 0})
            # re-read config each cycle so edits apply without restart
            try:
                cfg = self._cfg()
                full = core_config.ensure_ready()
                self._debug_cfg = full
                cfg = dict(cfg, webhook_url=core_config.shared_webhook(full, "poster"),
               bot_token=full.get("app", {}).get("bot_token") or "",
               bot_channel=(cfg.get("channel_id")
                            or full.get("app", {}).get("bot_channel_id") or ""))
            except Exception as e:
                self.log(f"config re-read failed ({e}) - keeping last good values")
            player_id = cfg.get("player_id")
            loop = [t for t in cfg.get("trade_loop", []) or [] if isinstance(t, dict)]
            if not loop:
                # Live editing publishes mid-run: an emptied loop is usually
                # the user rebuilding it (Edit pulls the trade out, Generate
                # puts it back), so park instead of killing the service.
                self.log("trade loop emptied - parked until trades are published")
                self._stats["activity"] = "Loop emptied - waiting for trades"
                while not loop and not self._stop_event.is_set():
                    self.sleep(5)
                    try:
                        loop = [t for t in self._cfg().get("trade_loop", []) or []
                                if isinstance(t, dict)]
                    except Exception:
                        loop = []
                if self._stop_event.is_set():
                    break
                self.log(f"loop refilled - resuming with {len(loop)} trade(s)")
                idx = 0  # fresh set - restart the rotation from the top
            self._stats["loop_size"] = len(loop)
            roli = cfg.get("roli_verification") or ""
            cookie = cfg.get("roblox_cookie") or ""
            delay_minutes = _safe_delay(cfg)
            # loop changed mid-run (user loaded a new one)? refresh the name
            # cache so Discord embeds show names, not raw numeric ids
            try:
                sig = json.dumps(loop, sort_keys=True)
            except (TypeError, ValueError):
                sig = None
            if sig != names_sig:
                names_sig = sig
                ids = []
                for t in loop:
                    ids += [i for i in t.get("offering", []) + t.get("asking_ids", [])
                            if str(i) != "__RANDOM__"]
                ok, failed = fetch_item_names(ids, self.log)
                if ok or failed:
                    self.log(f"item names: +{ok} cached, {failed} failed")
