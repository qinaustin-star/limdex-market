"""Tests for services.trade_alerter (no network)."""
import unittest
from unittest import mock

from services import trade_alerter as ta


def _item(name, value, rap, projected=False):
    return {"name": name, "value": value, "rap": rap, "id": 1,
            "is_tag": False, "is_projected": projected}


def _trade():
    return {"id": 7, "timestamp": 1, "player_id": 42, "player_name": "Trader",
            "offer_items": [_item("Dominus", 1200, 1100)],
            "offer_value": 1200, "offer_rap": 1100, "offer_robux": 0,
            "request_items": [_item("Cool Hat", 1000, 900)],
            "request_value": 1000, "request_rap": 900, "request_tags": []}


class TestNames(unittest.TestCase):
    def test_normalize_strips_parentheses_and_amounts(self):
        self.assertEqual(ta.normalize_item_name("Dominus Empyreus (13k)"),
                         "dominus empyreus")

    def test_parse_item_list_skips_blanks_and_comments(self):
        self.assertEqual(ta.parse_item_list("Cool Hat\n\n# comment\r\nCool Hat"),
                         {"cool hat"})


class TestExtraction(unittest.TestCase):
    def test_extract_js_variable_tolerates_trailing_comma(self):
        html = "var trade_ads = [{\"id\": 1,},];"
        self.assertEqual(ta.extract_js_variable(html, "trade_ads"),
                         [{"id": 1}])


class TestAds(unittest.TestCase):
    DETAILS = {"101": ["Dominus", "x", 1100, 1200, None, None, None, None, "", 1, 101],
               "102": ["Cool Hat", "x", 900, 1000, None, None, None, None, "", 1, 102]}

    def test_process_trade_ads_keeps_real_requests(self):
        ad = [7, 1, 42, "Trader", {"items": [101]}, {"items": [102], "tags": [1]}]
        (trade,) = ta.process_trade_ads([ad], self.DETAILS)
        self.assertEqual(trade["offer_value"], 1200)
        self.assertEqual(trade["request_value"], 1000)
        self.assertEqual(trade["request_tags"], ["Demand"])

    def test_process_trade_ads_skips_tag_only_requests(self):
        ad = [7, 1, 42, "Trader", {"items": [101]}, {"items": [1]}]
        self.assertEqual(ta.process_trade_ads([ad], self.DETAILS), [])

    def test_signature_and_profit(self):
        trade = _trade()
        self.assertEqual(ta.get_trade_signature(trade)[0], "42")
        analysis = ta.analyze_trade(trade, 10)
        self.assertTrue(analysis["is_good_deal"])
        self.assertAlmostEqual(analysis["profit_percentage"], 20.0)

    def test_zero_request_value_is_infinite_profit_when_positive(self):
        trade = _trade()
        trade.update(request_value=0, request_rap=0)
        analysis = ta.analyze_trade(trade, 10)
        self.assertEqual(analysis["profit_percentage"], float("inf"))


class TestProjectedIndex(unittest.TestCase):
    # Trade-page item_details shape: index 5 is Projected; API v3 differs.
    DETAILS = {
        "20641998": ["Crimson Destiny Turban", "CDT", 222744, 60000, 0,
                      1, None, None, "", 1, 20641998],
        "15054210": ["Tentacles Junior", "TJ", 21834, 22000, 2,
                      None, None, None, "", 1, 15054210],
    }

    def test_crimson_destiny_turban_is_projected(self):
        entry = ta._item_entry(20641998, self.DETAILS)
        self.assertTrue(entry["is_projected"])

    def test_tentacles_junior_is_not_projected(self):
        entry = ta._item_entry(15054210, self.DETAILS)
        self.assertFalse(entry["is_projected"])

    def test_avoid_projected_filters_live_shape(self):
        trade = _trade()
        trade["offer_items"] = [
            {"name": "Crimson Destiny Turban", "value": 60000, "rap": 222744,
             "id": 20641998, "is_tag": False, "is_projected": True}]
        self.assertFalse(ta.should_alert_trade(trade, set(), {"20641998"},
                                               False, True))
        self.assertTrue(ta.should_alert_trade(trade, set(), {"20641998"},
                                              False, False))


class TestFilters(unittest.TestCase):
    def test_require_all_needs_every_request_id(self):
        trade = _trade()
        trade["request_items"].append(_item("Rare", 1000, 900))
        trade["request_items"][1]["id"] = 2
        trade["request_value"] = 2000
        self.assertTrue(ta.should_alert_trade(trade, {"1"}, set(), False, False))
        self.assertFalse(ta.should_alert_trade(trade, {"1"}, set(), True, False))

    def test_avoid_projected_and_wanted_match(self):
        trade = _trade()
        trade["offer_items"][0]["is_projected"] = True
        self.assertFalse(ta.should_alert_trade(trade, set(), {"1"}, False, True))
        trade["offer_items"][0]["is_projected"] = False
        self.assertTrue(ta.should_alert_trade(trade, set(), {"1"}, False, True))

    def test_embed_shows_inventory_match_type(self):
        trade = _trade()
        payload = ta._cv2_trade(trade, ta.analyze_trade(trade, 0),
                                {"1"}, set(), 0, False, "7", "trade.png")
        self.assertEqual(payload["flags"], 32768)
        self.assertEqual(payload["allowed_mentions"]["users"], ["7"])
        self.assertNotIn("content", payload)
        self.assertNotIn("embeds", payload)


class TestHandle(unittest.TestCase):
    def test_no_webhook_logs_and_dedups(self):
        svc = ta.TradeAlertsService()
        trade = _trade()
        ctx = {"bot_token": "", "bot_channel": "", "user_id": "",
               "min_profit": 0, "avoid_projected": False,
               "require_all": False, "inventory": {"1"}, "wanted": set(),
               "ping_wanted": True, "ping_generic": True, "filters": {},
               "include_requesting_adds": True, "max_side_ratio": 0}
        # no bot credentials: clean skip, nothing remembered - the trade is
        # eligible again next scan instead of being silently deduped
        self.assertFalse(svc._handle_trade(trade, ctx))
        self.assertFalse(svc._handle_trade(trade, ctx))
        ctx["bot_token"] = "t"
        ctx["bot_channel"] = "c"
        with mock.patch.object(ta, "send_trade_alert", return_value=True):
            self.assertTrue(svc._handle_trade(trade, ctx))
            self.assertFalse(svc._handle_trade(trade, ctx))


if __name__ == "__main__":
    unittest.main()
