"""Trade alert hold checks must distinguish held, clear, and unknown."""
import unittest
from unittest.mock import patch

from services.trade_alerter import TradeAlertsService
from core import inventory
from services import trade_alerter as ta
from tests.test_trade_alerts import _trade


class HoldAlertTests(unittest.TestCase):
    def test_each_page_is_paced_and_backoff_increases_without_retry_header(self):
        service = TradeAlertsService()
        response = unittest.mock.Mock(status_code=200, headers={})
        with patch.object(service, "_http") as http, \
             patch.object(service, "sleep") as sleep, \
             patch.object(ta.time, "monotonic", return_value=100) as clock:
            http.return_value.get.return_value = response
            service._hold_get("https://inventory.roblox.com/one")
            service._hold_get("https://inventory.roblox.com/two")
            self.assertAlmostEqual(sleep.call_args.args[0], 1.1)
            response.status_code = 429
            with self.assertRaises(inventory.InventoryError):
                service._hold_get("https://inventory.roblox.com/three")
            first = service._hold_rates["roblox"]["until"]
            clock.return_value = first + 1
            with self.assertRaises(inventory.InventoryError):
                service._hold_get("https://inventory.roblox.com/four")
            self.assertGreaterEqual(service._hold_rates["roblox"]["until"] - clock.return_value, 120)

    def test_failed_second_page_never_returns_partial_clear_inventory(self):
        first = unittest.mock.Mock(status_code=200)
        first.json.return_value = {"data": [{"assetId": 1, "isOnHold": False}], "nextPageCursor": "more"}
        second = unittest.mock.Mock(status_code=429)
        with self.assertRaises(inventory.InventoryError):
            inventory.fetch_collectibles(123, fetcher=unittest.mock.Mock(side_effect=[first, second]), require_hold=True)

    def test_watched_survival_and_mutation_are_fresh_candidates(self):
        service = TradeAlertsService()
        trade = _trade()
        trade["offer_items"].append(dict(trade["offer_items"][0], id=2))
        ctx = {"hold_scope": "watched", "wanted": {"1", "2"}}
        with patch.object(service, "_held_items", return_value={"2"}):
            self.assertTrue(service._hold_blocked(trade, ctx))
        original = ta.get_trade_signature(trade)
        service._prune_pending([trade])
        self.assertIn(original, service._pending_holds)
        trade["offer_items"].pop()
        service._prune_pending([trade])
        self.assertNotIn(original, service._pending_holds)
        self.assertNotIn(ta.get_trade_signature(trade), service.processed_ads)

    def test_off_and_unmatched_watched_scopes_make_no_inventory_requests(self):
        service = TradeAlertsService()
        with patch.object(service, "_held_items") as fetch:
            self.assertFalse(service._hold_blocked(_trade(), {"hold_scope": "off", "wanted": {"1"}}))
            self.assertFalse(service._hold_blocked(_trade(), {"hold_scope": "watched", "wanted": {"99"}}))
            fetch.assert_not_called()

    def test_both_sources_fail_then_normal_alert_is_sent(self):
        service = TradeAlertsService()
        ctx = service._build_ctx({"inventory_ids": [1], "hold_scope": "all"}, {"app": {"bot_token": "t"}})
        ctx["bot_channel"] = "c"
        with patch("core.config.ensure_ready", return_value={}), \
             patch("core.inventory.fetch_collectibles", side_effect=inventory.InventoryError("private")), \
             patch.object(service, "_hold_get", side_effect=inventory.InventoryError("429")), \
             patch.object(ta, "send_trade_alert", return_value=True) as send:
            self.assertTrue(service._handle_trade(_trade(), ctx))
            self.assertEqual(send.call_count, 1)
            self.assertTrue(any("unknown" in line for line in service.log_tail()))

    def test_pending_clear_still_has_to_pass_current_range_filters(self):
        service = TradeAlertsService()
        trade = _trade()
        ctx = service._build_ctx({"inventory_ids": [1], "hold_scope": "all"}, {"app": {"bot_token": "t"}})
        ctx["bot_channel"] = "c"
        with patch.object(service, "_held_items", side_effect=[{"1"}, set()]), \
             patch.object(ta, "send_trade_alert", return_value=True) as send:
            self.assertFalse(service._handle_trade(trade, ctx))
            ctx["filters"] = {"1": (999999, None)}
            self.assertFalse(service._handle_trade(trade, ctx))
            send.assert_not_called()

    def test_malformed_inventory_is_unknown_not_empty(self):
        response = unittest.mock.Mock(status_code=200)
        response.json.return_value = {"unexpected": []}
        with self.assertRaises(inventory.InventoryError):
            inventory.fetch_collectibles(123, fetcher=lambda *a, **k: response, require_hold=True)

    def test_cache_expires_and_does_not_refetch_inside_ttl(self):
        service = TradeAlertsService()
        with patch("core.config.ensure_ready", return_value={}), \
             patch("core.inventory.fetch_collectibles", return_value=[{"asset_id": "1", "is_on_hold": True}]) as fetch, \
             patch.object(ta.time, "monotonic", return_value=100) as clock:
            self.assertEqual(service._held_items(123), {"1"})
            clock.return_value = 200
            self.assertEqual(service._held_items(123), {"1"})
            self.assertEqual(fetch.call_count, 1)
            clock.return_value = 281
            service._held_items(123)
            self.assertEqual(fetch.call_count, 2)

    def test_429_cooldown_covers_other_players_and_honors_retry_after(self):
        service = TradeAlertsService()
        response = unittest.mock.Mock(status_code=429, headers={"Retry-After": "120"})
        with patch.object(service, "_http") as http, patch.object(ta.time, "monotonic", return_value=100):
            http.return_value.get.return_value = response
            with self.assertRaises(inventory.InventoryError):
                service._hold_get("https://inventory.roblox.com/one")
            with self.assertRaises(inventory.InventoryError):
                service._hold_get("https://inventory.roblox.com/two")
            self.assertEqual(http.return_value.get.call_count, 1)
            self.assertGreaterEqual(service._hold_rates["roblox"]["until"], 220)

    def test_success_headers_exhausted_budget_prevents_next_page(self):
        service = TradeAlertsService()
        response = unittest.mock.Mock(status_code=200, headers={
            "x-ratelimit-remaining": "20000, 0", "x-ratelimit-reset": "0, 31"})
        with patch.object(service, "_http") as http, patch.object(ta.time, "monotonic", return_value=100):
            http.return_value.get.return_value = response
            service._hold_get("https://inventory.roblox.com/one")
            with self.assertRaises(inventory.InventoryError):
                service._hold_get("https://inventory.roblox.com/two")
            self.assertEqual(http.return_value.get.call_count, 1)

    def test_pending_current_ad_alerts_once_after_clear(self):
        service = TradeAlertsService()
        trade = _trade()
        ctx = service._build_ctx({"inventory_ids": [1], "hold_scope": "all"},
                                 {"app": {"bot_token": "t"}})
        ctx["bot_channel"] = "c"
        with patch.object(service, "_held_items", side_effect=[{"1"}, set()]), \
             patch.object(ta, "send_trade_alert", return_value=True) as send:
            self.assertFalse(service._handle_trade(trade, ctx))
            self.assertIn(ta.get_trade_signature(trade), service._pending_holds)
            self.assertTrue(service._handle_trade(trade, ctx))
            self.assertFalse(service._handle_trade(trade, ctx))
            self.assertEqual(send.call_count, 1)
            self.assertFalse(service._pending_holds)

    def test_pending_disappeared_ads_expire_without_sending(self):
        service = TradeAlertsService()
        trade = _trade()
        with patch.object(service, "_held_items", return_value={"1"}):
            self.assertTrue(service._hold_blocked(trade, {"hold_scope": "all", "wanted": set()}))
        self.assertTrue(service._pending_holds)
        service._prune_pending([])
        self.assertFalse(service._pending_holds)

    def test_missing_scoped_asset_is_unknown_not_off_hold(self):
        service = TradeAlertsService()
        with patch("core.config.ensure_ready", return_value={}), \
             patch("core.inventory.fetch_collectibles", return_value=[]):
            trade = {"player_id": 123, "offer_items": [{"id": 1, "is_tag": False}]}
            self.assertFalse(service._hold_blocked(trade, {"hold_scope": "all", "wanted": set()}))
            self.assertTrue(any("unknown" in line for line in service.log_tail()))

    def test_fallback_maps_instance_ids_to_assets(self):
        service = TradeAlertsService()
        response = unittest.mock.Mock(status_code=200, headers={})
        response.json.return_value = {"success": True, "playerPrivacyEnabled": False,
                                      "playerAssets": {"1": [10], "2": [20]},
                                      "holds": [20]}
        with patch("core.inventory.fetch_collectibles", side_effect=inventory.InventoryError("private")), \
             patch("core.config.ensure_ready", return_value={}), \
             patch.object(service, "_http") as http:
            http.return_value.get.return_value = response
            self.assertEqual(service._held_items(123), {"2"})

    def test_missing_hold_field_is_unknown(self):
        class Response:
            status_code = 200
            def json(self):
                return {"data": [{"assetId": 1}], "nextPageCursor": None}
        with self.assertRaises(inventory.InventoryError):
            inventory.fetch_collectibles(123, fetcher=lambda *a, **k: Response(), require_hold=True)

    def test_scope_only_checks_requested_offered_items(self):
        service = TradeAlertsService()
        trade = {"player_id": 123, "offer_items": [
            {"id": 1, "is_tag": False}, {"id": 2, "is_tag": False}]}
        with patch.object(service, "_held_items", return_value={"2"}, create=True):
            self.assertFalse(service._hold_blocked(trade, {"hold_scope": "watched", "wanted": {"1"}}))
            self.assertTrue(service._hold_blocked(trade, {"hold_scope": "all", "wanted": {"1"}}))
            self.assertFalse(service._hold_blocked(trade, {"hold_scope": "off", "wanted": {"1"}}))

    def test_unknown_hold_status_fails_open(self):
        service = TradeAlertsService()
        trade = {"player_id": 123, "offer_items": [{"id": 1, "is_tag": False}]}
        with patch.object(service, "_held_items", return_value=None, create=True):
            self.assertFalse(service._hold_blocked(trade, {"hold_scope": "all", "wanted": set()}))


if __name__ == "__main__":
    unittest.main()
