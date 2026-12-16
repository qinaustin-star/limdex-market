r"""Adurite Deals service: poll market -> cheapest qualifying Discord alerts.

Port of Adurite Alerter/Alerter.py as a service thread. Rolimons values load
once at startup; active seller, item, price and listing IDs suppress repeat alerts while
a listing remains on the market.
"""
from core import discord_connect, extensions
from services.base import BaseService
from adurite_api import (MAX_RATE, MarketAccessDenied, bounded_rate,
                         current_combos, fetch_market,
                         fetch_valued_items, find_deals, send_discord_alert,
                         uaid_field_summary, _cv2_deal)


class DealsService(BaseService):
    NAME = "deals"

    def __init__(self):
        super().__init__()
        self.active_alerts = set()

    def _cfg(self):
        from core import config as core_config
        return core_config.ensure_ready().get("adurite", {})

    def _build_ctx(self, cfg, shared):
        from core import config as core_config
        snipe_ids = cfg.get("snipe_item_ids", []) or []
        # An empty target list means "no snipe": run the value/rate filters over
        # every valued item rather than watching nothing.
        snipe_mode = bool(cfg.get("snipe_mode", True)) and bool(snipe_ids)
        app = shared.get("app", {}) if isinstance(shared, dict) else {}
        token, channel = discord_connect.resolve(
            "adurite", app.get("bot_token") or "", cfg.get("channel_id") or "")
        return {"bot_token": token, "bot_channel": channel,
                "user_id": core_config.shared_mention(shared, "adurite"),
                "ping_wanted": bool(app.get("ping_wanted")),
                "ping_generic": bool(app.get("ping_generic")),
                "max_rate": bounded_rate(cfg.get("max_rate", MAX_RATE)),
                "toggles": cfg.get("payment_toggles", {}),
                "snipe_mode": snipe_mode,
                "helper_auto": cfg.get("helper_auto", True) is True,
                "public_uaid_only": cfg.get("public_uaid_only") is True,
                "snipe_ids": snipe_ids,
                "blacklist": cfg.get("blacklist_ids", []),
                "interval": float(cfg.get("poll_interval", 2) or 0)}

    def _load_valued(self, ctx, min_value, max_value):
        """Valued-item basis with retries: one Rolimons blip at startup must
        not kill the service. self.sleep between attempts so Stop still lands
        instantly; None when stopping or still failing after 3 tries."""
        for attempt in range(3):
            try:
                return fetch_valued_items(snipe_mode=ctx["snipe_mode"],
                                          snipe_ids=ctx["snipe_ids"],
                                          min_value=min_value,
                                          max_value=max_value,
                                          blacklist_ids=ctx["blacklist"])
            except Exception as e:
                if attempt < 2 and not self._stop_event.is_set():
                    self.log(f"valued-item load failed ({e}) - retrying…")
                    self.sleep(30)
                else:
                    self.log(f"valued-item load failed: {e}")
        return None

    def _handle_market(self, listings, exchange_rate, valued, ctx):
        self.dlog(f"cycle: {len(listings or [])} listing(s), "
                  f"{len(valued or {})} tracked item(s), rate={exchange_rate}")
        self.active_alerts.intersection_update(current_combos(listings))
        deals = find_deals(listings, valued, ctx["max_rate"], ctx["toggles"],
                           log=self.dlog, public_uaid_only=ctx.get("public_uaid_only", False))
        new = [d for d in deals if d["combo_key"] not in self.active_alerts]
        self.dlog(f"cycle: {len(deals)} qualifying deal(s), {len(new)} new "
                  f"({len(deals) - len(new)} dedup-suppressed)")
        sent = []
        for deal in new:
            summary = (f"{deal['name']} ${deal['price']:.2f} "
                       f"(${deal['rate']:.4f}/1k {deal['rate_basis']})")
            if not (ctx.get("bot_token") and ctx.get("bot_channel")):
                self.log(f"no bot token/channel - {summary}")
                continue
            # Sniped targets ping via the wanted toggle, market deals via
            # the generic one - same buckets as the trade alerter.
            ping = ctx["user_id"] if ctx[
                "ping_wanted" if deal.get("sniped") else "ping_generic"] else ""
            try:
                cv2 = _cv2_deal(deal, exchange_rate, ping,
                                helper_links=ctx.get("helper_auto", False) and extensions.connected("adurite"))
                delivered = send_discord_alert("", None,
                                               bot_token=ctx.get("bot_token"),
                                               bot_channel=ctx.get("bot_channel"),
                                               cv2=cv2)
            except Exception as e:
                self._stats["errors"] = self._stats.get("errors", 0) + 1
                self.log(f"deal send FAILED for {deal['name']}: {e}")
                continue
            if not delivered:
                self.log(f"deal send skipped for {deal['name']} "
                         f"(missing Discord destination)")
                continue
            self.active_alerts.add(deal["combo_key"])
            sent.append(deal)
            self.log(f"alerted {summary}")
        self._stats["deals"] = self._stats.get("deals", 0) + len(new)
        self._stats["alerts"] = self._stats.get("alerts", 0) + len(sent)
        return sent

    def run(self):
        self._stats.pop("last_error", None)
        reported_fields = False
        cfg = self._cfg()
        from core import config as core_config
        shared = core_config.ensure_ready()
        self._debug_cfg = shared
        min_value = cfg.get("min_value")
        max_value = cfg.get("max_value")
        ctx = self._build_ctx(cfg, shared)
        self.log(f"snipe mode: {ctx['snipe_mode']}, max rate: ${ctx['max_rate']}/1k, "
                 f"interval: {ctx['interval']}s")
        if ctx["snipe_mode"]:
            desc = (f"SNIPE MODE ACTIVE - only watching targeted items. "
                    f"Targets: {len(ctx['snipe_ids'])} item(s). "
                    f"Max rate: <= ${ctx['max_rate']:.2f} per 1k value (RAP fallback)")
        else:
            desc = (f"Limits: <= ${ctx['max_rate']:.2f} per 1k value. "
                    f"Values: {min_value} to {max_value}")
        self.log(desc)
        if not (ctx.get("bot_token") and ctx.get("bot_channel")):
            self.log("no Discord destination - deals will only be logged")
        valued = self._load_valued(ctx, min_value, max_value)
        if valued is None:
            if not self._stop_event.is_set():
                self.log("no valued-item basis - stopping")
            return
        val_sig = (ctx["snipe_mode"], sorted(ctx["snipe_ids"] or []),
                   sorted(ctx["blacklist"] or []), min_value, max_value)
        self.log(f"tracking {len(valued)} item(s)")
        self._stats.update({"scans": 0, "deals": 0, "alerts": 0, "errors": 0})
        while not self._stop_event.is_set():
            try:
                # settings truly apply live: rebuild the whole context every
                # cycle, and reload the valued-item basis when the watched set
                # or value window changed (snipe edits, mode flip, min/max)
                shared = core_config.ensure_ready()
                self._debug_cfg = shared
                cfg = self._cfg()
                ctx = self._build_ctx(cfg, shared)
                min_value = cfg.get("min_value")
                max_value = cfg.get("max_value")
                sig = (ctx["snipe_mode"], sorted(ctx["snipe_ids"] or []),
                       sorted(ctx["blacklist"] or []), min_value, max_value)
                if sig != val_sig:
                    val_sig = sig
                    fresh = self._load_valued(ctx, min_value, max_value)
                    if fresh is not None:
                        valued = fresh
                        self.log(f"settings changed - now tracking "
                                 f"{len(valued)} item(s)")
                self._stats["scans"] += 1
                self._stats["activity"] = "Polling the Adurite market…"
                self.dlog(f"scan #{self._stats['scans']}: snipe={ctx['snipe_mode']} "
                          f"max_rate=${ctx['max_rate']}/1k "
                          f"toggles={[k for k, v in ctx['toggles'].items() if v]}")
                result = fetch_market(cookies=cfg.get("cookies", {}),
                                      sleep=self.sleep)
                if result is None:
                    if self._stop_event.is_set():
                        break
                    self._stats["errors"] += 1
                    self.log("market fetch failed - skipping cycle")
                    self._stats["activity"] = "Market fetch failed — retrying…"
                else:
                    listings, rate = result
                    if listings and not reported_fields:
                        self.log(uaid_field_summary(listings))
                        reported_fields = True
                    new = self._handle_market(listings, rate, valued, ctx)
                    if new:
                        self.log(f"{len(new)} new deal(s) from {len(listings)} listing(s)")
                    else:
                        self.dlog(f"no new deals from {len(listings)} listing(s)")
                    self._stats["activity"] = (
                        f"Watching {len(valued)} item(s) — "
                        f"{self._stats['deals']} deal(s) found so far")
            except MarketAccessDenied as exc:
                self._stats["errors"] += 1
                self._stats["last_error"] = str(exc)
                self.log(str(exc))
                return
            except Exception as e:
                self._stats["errors"] += 1
                self.log_exception(f"deals scan failed: {e}")
            self.sleep(ctx["interval"])
