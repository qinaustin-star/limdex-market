"""Selected inventory copies must bound inventory-based alert matches."""
from collections import Counter
from unittest import TestCase, mock

from services import trade_alerter as alerts
from tests.test_trade_alerter_filters import _trade
from tests import test_request_alternatives as alternatives_tests


CROWN = 10159600649
EGG = 153563557


def crown_ad(copies, extra=()):
    trade = _trade([999], [CROWN] * copies + list(extra), 200000, 38000 * copies)
    trade.update(player_id=77, player_name="Fixture", request_robux=0,
                 offer_rap=200000, request_rap=35000 * copies)
    return trade


class CrownQuantityTests(TestCase):
    def test_scraped_duplicate_requests_reach_the_quantity_filter(self):
        details = {str(CROWN): ["8-Bit Royal Crown", "", 35000, 38000, None, None],
                   "999": ["Fixture offer", "", 200000, 200000, None, None]}
        (trade,) = alerts.process_trade_ads(
            [[1, 1, 77, "Fixture", {"items": [999]}, {"items": [CROWN] * 3}]], details)
        self.assertEqual(len(trade['request_items']), 3)
        self.assertFalse(alerts._inventory_match(trade, Counter({str(CROWN): 2}), False))
        self.assertTrue(alerts._inventory_match(trade, Counter({str(CROWN): 3}), False))

    def test_one_two_and_three_selected_copies_bound_both_matching_modes(self):
        for selected in (1, 2, 3):
            for requested in (1, 2, 3, 4):
                for require_all in (False, True):
                    with self.subTest(selected=selected, requested=requested, strict=require_all):
                        ctx = alerts.TradeAlertsService()._build_ctx(
                            {"inventory_ids": [CROWN] * selected}, {})
                        self.assertEqual(ctx["inventory"][str(CROWN)], selected)
                        self.assertEqual(alerts.should_alert_trade(
                            crown_ad(requested), ctx["inventory"], set(), require_all, False),
                            requested <= selected)

    def test_other_selected_items_do_not_hide_an_excess_crown_request(self):
        inventory = Counter({str(CROWN): 2, str(EGG): 1})
        for strict in (False, True):
            self.assertTrue(alerts.should_alert_trade(
                crown_ad(2, [EGG]), inventory, set(), strict, False))
            self.assertFalse(alerts.should_alert_trade(
                crown_ad(3, [EGG]), inventory, set(), strict, False))
        self.assertTrue(alerts.should_alert_trade(
            crown_ad(2, [123]), inventory, set(), False, False))
        self.assertFalse(alerts.should_alert_trade(
            crown_ad(2, [123]), inventory, set(), True, False))

    def test_quantity_does_not_replace_range_or_wanted_filters(self):
        inventory = Counter({str(CROWN): 2})
        self.assertFalse(alerts.should_alert_trade(crown_ad(2), inventory, set(), False,
            False, {str(CROWN): (None, 100000)}))
        # A separate wanted-item match keeps its existing behavior.
        self.assertTrue(alerts.should_alert_trade(
            crown_ad(3), inventory, {"999"}, False, False))

    def test_service_filters_excess_copies_before_notification_or_fallback(self):
        for selected, requested, expected in ((1, 2, False), (2, 2, True), (2, 3, False), (3, 3, True)):
            service = alerts.TradeAlertsService()
            ctx = service._build_ctx({"inventory_ids": [CROWN] * selected,
                "channel_id": "fixture", "request_alternatives_enabled": True,
                "max_side_ratio_enabled": False}, {"app": {"bot_token": "fixture"}})
            ad = crown_ad(requested)
            with self.subTest(selected=selected, requested=requested), \
                    mock.patch.object(alerts, "send_trade_alert", return_value=True) as send:
                self.assertEqual(service._handle_trade(ad, ctx), expected)
                self.assertEqual(send.call_count, int(expected))
                if expected:
                    self.assertEqual(send.call_args.args[4][str(CROWN)], selected)

    def test_removing_a_top_copy_takes_effect_in_the_next_scan_context(self):
        service = alerts.TradeAlertsService()
        cfg = {"inventory_ids": [CROWN, CROWN]}
        before = service._build_ctx(cfg, {})
        cfg["inventory_ids"].pop()
        after = service._build_ctx(cfg, {})
        self.assertTrue(alerts._inventory_match(crown_ad(2), before["inventory"], False))
        self.assertFalse(alerts._inventory_match(crown_ad(2), after["inventory"], False))
        self.assertTrue(alerts._inventory_match(crown_ad(1), after["inventory"], False))


class SavedCrownQuantityTests(TestCase):
    setUp = alternatives_tests.AlternativesConfigTest.setUp

    def test_config_save_and_reload_preserve_copy_counts_used_by_matching(self):
        ids = [str(CROWN)] * 3
        response = self.app.post('/api/config', json={'trade_alerts': {'inventory_ids': ids}})
        self.assertEqual(response.status_code, 200)
        saved = self.app.get('/api/config').get_json()['trade_alerts']
        self.assertEqual(saved['inventory_ids'], ids)
        ctx = alerts.TradeAlertsService()._build_ctx(saved, {})
        self.assertTrue(alerts._inventory_match(crown_ad(3), ctx['inventory'], False))
        self.assertFalse(alerts._inventory_match(crown_ad(4), ctx['inventory'], False))
