r"""Adurite Deals service: poll market -> cheapest qualifying Discord alerts.

Port of Adurite Alerter/Alerter.py as a service thread. Rolimons values load
once at startup; active seller:item:price combos suppress repeat alerts while
a listing remains on the market.
"""
from services.base import BaseService
from adurite_api import (create_discord_payload, current_combos, fetch_market,
                         fetch_valued_items, find_deals, send_discord_alert)


class DealsService(BaseService):
    NAME = "deals"

    def __init__(self):
        super().__init__()
        self.active_alerts = set()

    def _cfg(self):
        from core import config as core_config
        return core_config.ensure_ready().get("adurite", {})

    def _handle_market(self, listings, exchange_rate, valued, ctx):
        self.dlog(f"cycle: {len(listings or [])} listing(s), "
                  f"{len(valued or {})} tracked item(s), rate={exchange_rate}")
        self.active_alerts.intersection_update(current_combos(listings))
        deals = find_deals(listings, valued, ctx["max_rate"], ctx["toggles"],
                           log=self.dlog)
        new = [d for d in deals if d["combo_key"] not in self.active_alerts]
        self.dlog(f"cycle: {len(deals)} qualifying deal(s), {len(new)} new "
                  f"({len(deals) - len(new)} dedup-suppressed)")
        for deal in new:
            if not ctx["webhook"]:
                self.log(f"no webhook - {deal['name']} ${deal['price']:.2f} "
                         f"(${deal['rate']:.4f}/1k {deal['rate_basis']})")
            else:
                payload = create_discord_payload(deal, exchange_rate,
                                                 ctx["user_id"])
                send_discord_alert(ctx["webhook"], payload)
                self.log(f"alerted {deal['name']} ${deal['price']:.2f} "
                         f"(${deal['rate']:.4f}/1k {deal['rate_basis']})")
            self.active_alerts.add(deal["combo_key"])
        self._stats["deals"] = self._stats.get("deals", 0) + len(new)
        self._stats["alerts"] = self._stats.get("alerts", 0) + len(new)
        return new

    def run(self):
        cfg = self._cfg()
        from core import config as core_config
        shared = core_config.ensure_ready()
        self._debug_cfg = shared
        min_value = cfg.get("min_value")
        max_value = cfg.get("max_value")
        ctx = {"webhook": core_config.shared_webhook(shared, "adurite"),
               "user_id": core_config.shared_mention(shared, "adurite"),
               "max_rate": float(cfg.get("max_rate", 10.0) or 0),
               "toggles": cfg.get("payment_toggles", {}),
               "snipe_mode": bool(cfg.get("snipe_mode", True)),
               "snipe_ids": cfg.get("snipe_item_ids", []),
               "interval": float(cfg.get("poll_interval", 2) or 0)}
        self.log(f"snipe mode: {ctx['snipe_mode']}, max rate: ${ctx['max_rate']}/1k, "
                 f"interval: {ctx['interval']}s")
        if ctx["webhook"]:
            from datetime import datetime, timezone
            import requests
            if ctx["snipe_mode"]:
                desc = (f"🎯 **SNIPE MODE ACTIVE** — only watching targeted items.\n"
                        f"**Targets:** {len(ctx['snipe_ids'])} item(s)\n"
                        f"**Max Rate:** ≤ ${ctx['max_rate']:.2f} per 1k value (RAP fallback)")
            else:
                desc = (f"Limits: ≤ ${ctx['max_rate']:.2f} per 1k value\n"
                        f"Values: {min_value} to {max_value}")
            try:
                requests.post(ctx["webhook"], json={"embeds": [{
                    "title": "🟢 Adurite Alerter Started", "description": desc,
                    "color": 0xFF6B00 if ctx["snipe_mode"] else 0x3498DB,
                    "timestamp": datetime.now(timezone.utc).isoformat()}]},
                    timeout=10)
            except Exception as e:
                self.log(f"startup message failed: {e}")
        else:
            self.log("no webhook_url - deals will only be logged")
        try:
            valued = fetch_valued_items(snipe_mode=ctx["snipe_mode"],
                                        snipe_ids=ctx["snipe_ids"],
                                        min_value=min_value, max_value=max_value)
        except Exception as e:
            self.log(f"valued-item load failed: {e}")
            return
        self.log(f"tracking {len(valued)} item(s)")
        self._stats.update({"scans": 0, "deals": 0, "alerts": 0, "errors": 0})
        while not self._stop_event.is_set():
            try:
                # re-read config each cycle so edits (incl. debug) apply live
                self._debug_cfg = core_config.ensure_ready()
                self._stats["scans"] += 1
                self._stats["activity"] = "Polling the Adurite market…"
                self.dlog(f"scan #{self._stats['scans']}: snipe={ctx['snipe_mode']} "
                          f"max_rate=${ctx['max_rate']}/1k "
                          f"toggles={[k for k, v in ctx['toggles'].items() if v]}")
                result = fetch_market(cookies=cfg.get("cookies", {}))
                if result is None:
                    self._stats["errors"] += 1
                    self.log("market fetch failed - skipping cycle")
                    self._stats["activity"] = "Market fetch failed — retrying…"
                else:
                    listings, rate = result
                    new = self._handle_market(listings, rate, valued, ctx)
                    self.log(f"{len(new)} new deal(s) from {len(listings)} listing(s)"
                             if new else
                             f"no new deals from {len(listings)} listing(s)")
                    self._stats["activity"] = (
                        f"Watching {len(valued)} item(s) — "
                        f"{self._stats['deals']} deal(s) found so far")
            except Exception as e:
                self._stats["errors"] += 1
                self.log(f"deals scan failed: {e}")
            self.sleep(ctx["interval"])
