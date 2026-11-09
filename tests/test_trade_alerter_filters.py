"""Per-item value-range filters in should_alert_trade / _range_ok."""
import unittest
from unittest import mock

from services.trade_alerter import (should_alert_trade, _range_ok,
                                   _filters_normalize, process_trade_ads,
                                   TradeAlertsService)


def _item(item_id, value=1000, rap=0):
    return {"name": f"item{item_id}", "value": value, "rap": rap,
            "id": item_id, "is_tag": False, "is_projected": False}


def _trade(offer_ids, request_ids, offer_value, request_value):
    return {"id": 1, "offer_items": [_item(i) for i in offer_ids],
            "request_items": [_item(i) for i in request_ids],
            "offer_value": offer_value, "request_value": request_value,
            "offer_robux": 0}


# Wanted item 10 is offered; its filter gates on the REQUEST total.
WANTED_TRADE = _trade(offer_ids=[10], request_ids=[99],
                      offer_value=50000, request_value=30000)
# Inventory item 20 is requested; its filter gates on the OFFER total.
INV_TRADE = _trade(offer_ids=[99], request_ids=[20],
                   offer_value=40000, request_value=30000)


class NormalizeTest(unittest.TestCase):
    def test_non_mapping_config_is_ignored(self):
        for raw in (None, [], ["junk"], "junk", 10):
            with self.subTest(raw=raw):
                self.assertEqual(_filters_normalize(raw), {})

    def test_invalid_bound_drops_whole_entry(self):
        for bound in (-1, "junk", True, float("inf"), float("nan")):
            with self.subTest(bound=bound):
                self.assertEqual(_filters_normalize(
                    {"10": {"min": bound, "max": 40000}}), {})

    def test_blank_bounds_are_open(self):
        self.assertEqual(_filters_normalize(
            {"10": {"min": "", "max": "30000"},
             "20": {"min": "  ", "max": ""}}),
            {"10": (None, 30000.0)})

    def test_keeps_valid(self):
        f = _filters_normalize({"10": {"min": 100, "max": 200},
                                "20": {"min": None, "max": 50}})
        self.assertEqual(f["10"], (100.0, 200.0))
        self.assertEqual(f["20"], (None, 50.0))

    def test_drops_malformed(self):
        f = _filters_normalize({"a": {"min": None, "max": None},   # empty
                                "b": {"min": 10, "max": 5},        # inverted
                                "c": {"min": -3, "max": None},     # negative
                                "d": "junk", "e": None})
        self.assertEqual(f, {})


class RangeGateTest(unittest.TestCase):
    def test_both_boundaries_are_inclusive(self):
        self.assertTrue(_range_ok(WANTED_TRADE, set(), {"10"},
                                  {"10": (30000, 30000)}))

    def test_stale_second_filter_cannot_trigger_bypass(self):
        trade = _trade([10], [99], 50000, 30000)
        self.assertFalse(_range_ok(trade, set(), {"10"},
                                   {"10": (999999, None),
                                    "99": (999999, None)}))

    def test_split_side_filtered_items_bypass(self):
        trade = _trade([10], [20], 1, 1)
        self.assertTrue(_range_ok(trade, {"20"}, {"10"},
                                  {"10": (999999, None),
                                   "20": (999999, None)}))

    def test_no_filters_passes(self):
        self.assertTrue(_range_ok(WANTED_TRADE, set(), {"10"}, None))
        self.assertTrue(_range_ok(WANTED_TRADE, set(), {"10"}, {}))

    def test_wanted_gates_request_total(self):
        f = {"10": (20000, 40000)}
        self.assertTrue(_range_ok(WANTED_TRADE, set(), {"10"}, f))
        self.assertFalse(_range_ok(WANTED_TRADE, set(), {"10"},
                                   {"10": (31000, 40000)}))

    def test_inventory_gates_offer_total(self):
        f = {"20": (30000, 50000)}
        self.assertTrue(_range_ok(INV_TRADE, {"20"}, set(), f))
        self.assertFalse(_range_ok(INV_TRADE, {"20"}, set(),
                                   {"20": (None, 39000)}))

    def test_open_ended_bounds(self):
        self.assertTrue(_range_ok(WANTED_TRADE, set(), {"10"},
                                  {"10": (None, 30000)}))
        self.assertFalse(_range_ok(WANTED_TRADE, set(), {"10"},
                                   {"10": (None, 29999)}))

    def test_two_filtered_items_bypass(self):
        # both filtered ids present -> range ignored entirely
        t = _trade(offer_ids=[10, 20], request_ids=[99],
                   offer_value=10, request_value=10)
        f = {"10": (999999, None), "20": (999999, None)}
        self.assertTrue(_range_ok(t, {"20"}, {"10"}, f))

    def test_filtered_item_wrong_side_is_no_constraint(self):
        # wanted item 10 appearing in the REQUEST side has no defined check
        t = _trade(offer_ids=[99], request_ids=[10, 5],
                   offer_value=1, request_value=1)
        self.assertTrue(_range_ok(t, set(), {"10"}, {"10": (999999, None)}))

    def test_stale_filter_for_unpicked_item_ignored(self):
        # filter exists but item is in neither pick list -> no constraint
        self.assertTrue(_range_ok(WANTED_TRADE, set(), {"99"},
                                  {"10": (999999, None)}))


class ShouldAlertTest(unittest.TestCase):
    def test_requesting_adds_setting_covers_both_match_types(self):
        for trade, inventory, wanted in (
                (WANTED_TRADE, set(), {"10"}),
                (INV_TRADE, {"20"}, set())):
            trade = dict(trade, requesting_adds=True)
            with self.subTest(inventory=inventory, wanted=wanted):
                self.assertTrue(should_alert_trade(
                    trade, inventory, wanted, False, False))
                self.assertFalse(should_alert_trade(
                    trade, inventory, wanted, False, False,
                    include_requesting_adds=False))

    def test_adds_exclusion_is_not_bypassed_by_two_ranges(self):
        trade = dict(_trade([10], [20], 1, 1), requesting_adds=True)
        self.assertFalse(should_alert_trade(
            trade, {"20"}, {"10"}, False, False,
            {"10": (999999, None), "20": (999999, None)},
            include_requesting_adds=False))

    def test_no_adds_still_passes_with_setting_off(self):
        self.assertTrue(should_alert_trade(
            WANTED_TRADE, set(), {"10"}, False, False,
            include_requesting_adds=False))

    def test_context_defaults_adds_on_and_honors_off(self):
        service = TradeAlertsService()
        self.assertTrue(service._build_ctx({}, {})["include_requesting_adds"])
        self.assertFalse(service._build_ctx(
            {"include_requesting_adds": False}, {})["include_requesting_adds"])

    def test_out_of_range_blocks_alert(self):
        self.assertFalse(should_alert_trade(
            WANTED_TRADE, set(), {"10"}, False, False,
            {"10": (31000, None)}))

    def test_in_range_alerts(self):
        self.assertTrue(should_alert_trade(
            WANTED_TRADE, set(), {"10"}, False, False,
            {"10": (20000, 40000)}))

    def test_unfiltered_wanted_still_alerts(self):
        self.assertTrue(should_alert_trade(
            WANTED_TRADE, set(), {"10"}, False, False, {"55": (1, 2)}))


class ParsedTradeTest(unittest.TestCase):
    def test_rap_fallback_and_request_adds_marker(self):
        details = {"101": ["Offered", "", 50000, -1, None, None],
                   "102": ["Requested", "", 30000, 30000, None, None]}
        for request in ({"items": [102], "tags": [10]},
                        {"items": [102, 10]}):
            with self.subTest(request=request):
                (trade,) = process_trade_ads(
                    [[1, 1, 1, "Trader", {"items": [101]}, request]], details)
                self.assertEqual(trade["offer_value"], 50000)
                self.assertEqual(trade["request_value"], 30000)
                self.assertTrue(trade["requesting_adds"])

    def test_other_tags_and_offered_adds_do_not_mark_request(self):
        details = {"101": ["Offered", "", 50000, 50000, None, None],
                   "102": ["Requested", "", 30000, 30000, None, None]}
        (trade,) = process_trade_ads(
            [[1, 1, 1, "Trader", {"items": [101, 10]},
              {"items": [102], "tags": [1, 5]}]], details)
        self.assertFalse(trade["requesting_adds"])
        self.assertEqual(trade["offer_value"], 50000)
        self.assertEqual(trade["request_value"], 30000)

    def test_service_applies_adds_setting_before_alerting(self):
        service = TradeAlertsService()
        (trade,) = process_trade_ads(
            [[1, 1, 1, "Trader", {"items": [101]},
              {"items": [102], "tags": [10]}]],
            {"101": ["Offered", "", 50000, 50000, None, None],
             "102": ["Requested", "", 30000, 30000, None, None]})
        ctx = service._build_ctx(
            {"wanted_ids": [101], "include_requesting_adds": False,
             "channel_id": "own_chan"},
            {"app": {"bot_token": "t", "bot_channel_id": "c"}})
        self.assertFalse(service._handle_trade(trade, ctx))
        ctx["include_requesting_adds"] = True
        with mock.patch("services.trade_alerter.send_trade_alert",
                        return_value=True):
            self.assertTrue(service._handle_trade(trade, ctx))

    def test_ctx_channel_is_service_scope_only(self):
        service = TradeAlertsService()
        ctx = service._build_ctx(
            {"channel_id": "own_chan"},
            {"app": {"bot_token": "t", "bot_channel_id": "shared"}})
        self.assertEqual(ctx["bot_channel"], "own_chan")
        self.assertEqual(ctx["bot_token"], "t")
        # no per-service channel and no shared fallback: empty, never shared
        ctx = service._build_ctx(
            {}, {"app": {"bot_token": "t", "bot_channel_id": "shared"}})
        self.assertEqual(ctx["bot_channel"], "")


if __name__ == "__main__":
    unittest.main()
