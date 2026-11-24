import time
import unittest
from contextlib import nullcontext
from decimal import Decimal
from unittest.mock import Mock, patch

import requests

from core import ad_valuation, routility_ads
from services.ad_poster import AdPosterService
from services.trade_alerter import (
    TradeAlertsService, _item_range_error, analyze_trade, get_trade_signature, process_trade_ads,
    should_alert_trade,
)


class RoUtilityAdsTest(unittest.TestCase):
    def test_two_matching_items_use_their_individual_filter_sources(self):
        trade = {"offer_items": [{"id": 101, "value": 100, "is_tag": False},
                                 {"id": 102, "value": 200, "is_tag": False}],
                 "request_items": [{"id": 103, "value": 500, "is_tag": False}],
                 "offer_value": 300, "request_value": 500}
        ctx = {"wanted": {"101", "102"}, "inventory": set(),
               "prices": {"103": {"routility_value": 750}},
               "item_filters": {"101": ("rolimons_value", None, 500),
                                "102": ("routility_value", 700, 800)}}
        self.assertIsNone(_item_range_error(trade, ctx))
        ctx["item_filters"]["102"] = ("routility_value", 700, 740)
        self.assertEqual(_item_range_error(trade, ctx), "filtered")
        ctx["item_filters"]["102"] = ("routility_value", 700, 800)
        ctx["item_filters"]["101"] = ("rolimons_value", None, 499)
        self.assertEqual(_item_range_error(trade, ctx), "filtered")

    def test_usd_filter_prices_cash_items_and_both_robux_legs(self):
        row = {
            "id": "mixed", "created_at": int(time.time()), "roblox_id": "272",
            "offering": [{"asset_id": "101", "usd": 40},
                         {"asset_id": "robux-1", "robux": 1000},
                         {"asset_id": "usd-1", "usd": 10}],
            "looking_for": [{"asset_id": "102", "usd": 20},
                            {"asset_id": "robux-2", "robux": 1000},
                            {"asset_id": "usd-2", "usd": 5}],
            "offering_robux": 1000, "looking_robux": 1000,
        }
        parsed = routility_ads.normalize_ad(row, {}, include_cash=True)
        catalog = {"101": ["Crown", "", 100, 200, 200, 0],
                   "102": ["Hat", "", 110, 0, 0, 0]}
        trade, = process_trade_ads([parsed], catalog, source="routility")
        self.assertEqual((trade["offer_usd"], trade["request_usd"]), (10, 5))
        prices = {"101": {"routility_usd": 40}, "102": {"routility_usd": 20}}
        self.assertIsNone(ad_valuation.price_trade(trade, "routility_usd", prices, None))
        self.assertIsNone(ad_valuation.price_trade(trade, "routility_usd", {}, Decimal("5")))
        priced = ad_valuation.price_trade(trade, "routility_usd", prices, Decimal("5"))
        self.assertEqual((priced["offer_value"], priced["request_value"]), (53.5, 30))
        self.assertEqual(analyze_trade(priced, 0)["profit"], 23.5)
        self.assertTrue(should_alert_trade(priced, [], {"101"}, False, False, {"101": (30, 30)}))
        self.assertFalse(should_alert_trade(priced, [], {"101"}, False, False, {"101": (None, 29)}))

    def test_usd_alert_mode_can_use_rolimons_ads(self):
        catalog = {"101": ["Crown", "", 100, 200, 200, 0],
                   "102": ["Hat", "", 110, 0, 0, 0]}
        row = ["ad", 1, 272, "trader", {"items": [101], "robux": 1000}, {"items": [102]}]
        trade, = process_trade_ads([row], catalog)
        prices = {"101": {"routility_usd": 40}, "102": {"routility_usd": 20}}
        priced = ad_valuation.price_trade(trade, "routility_usd", prices, Decimal("5"))
        self.assertEqual((priced["offer_value"], priced["request_value"]), (43.5, 20))

    def test_cash_post_requires_linked_discord_and_keeps_amount(self):
        session = Mock()
        account = {"roblox_id": "272"}
        session.get.return_value = Mock(status_code=200, headers={}, json=lambda: account)
        trade = {"offering": [], "asking_ids": [102], "asking_tags": [], "offer_robux": 0,
                 "offer_usd": 12.35}
        with patch.object(requests, "Session", return_value=nullcontext(session)):
            outcome, reason, _ = routility_ads.post_ad(trade, 272, {}, lambda: nullcontext(True))
            self.assertEqual(outcome, "skip")
            self.assertIn("Discord", reason)
            session.post.assert_not_called()
            account["discord"] = {"username": "trader"}
            session.get.side_effect = [
                session.get.return_value,
                Mock(status_code=200, headers={}, json=lambda: {}),
                Mock(status_code=200, headers={}, json=lambda: {"csrf": "token"}),
            ]
            session.post.return_value = Mock(status_code=201, json=lambda: {"id": "cash"})
            self.assertEqual(routility_ads.post_ad(
                trade, 272, {}, lambda: nullcontext(True)
            )[0], "posted")
        slot, = session.post.call_args.kwargs["json"]["offering"]
        self.assertTrue(slot["asset_id"].startswith("usd-"))
        self.assertEqual(slot["usd"], 12.35)

    def test_normalization_uses_rolimons_values_and_keeps_duplicate_items(self):
        row = {
            "id": "ad_1", "created_at": int(time.time()), "roblox_id": "272",
            "offering": [{"asset_id": "101", "value": 90000}] * 2,
            "looking_for": [{"asset_id": "102"}, {"type": "tag", "tag": "adds"}],
            "offering_robux": 25,
        }
        self.assertIsNone(routility_ads.normalize_ad(dict(row, note="DM to buy"), {}))
        self.assertIsNone(routility_ads.normalize_ad(
            dict(row, offering=[{"asset_id": "usd-100"}]), {"adds": 10}))
        parsed = routility_ads.normalize_ad(row, {"adds": 10})
        catalog = {"101": ["Crown", "", 100, 200, 200, 0],
                   "102": ["Hat", "", 110, 0, 0, 0]}
        trade, = process_trade_ads([parsed], catalog)
        self.assertEqual([i["id"] for i in trade["offer_items"]], [101, 101])
        self.assertEqual(trade["offer_value"], 400)
        self.assertEqual(trade["offer_robux"], 25)
        self.assertTrue(trade["requesting_adds"])
        self.assertNotEqual(get_trade_signature(trade),
                            get_trade_signature(dict(trade, source="routility")))

    def test_routility_failure_keeps_rolimons_results(self):
        service = TradeAlertsService()
        trade = {"id": "rolimons ad"}
        with patch.object(service, "scrape", return_value=[trade]), patch.object(
            service, "_scrape_routility", side_effect=requests.Timeout
        ):
            self.assertEqual(service._scan_feeds({"routility_enabled": True}),
                             ([trade], "RoUtility reconnecting"))

    def test_post_uses_signed_in_account_csrf_and_shared_trade(self):
        session = Mock()
        session.get.side_effect = [
            Mock(status_code=200, headers={}, json=lambda: {"roblox_id": "272"}),
            Mock(status_code=200, headers={}, json=lambda: {"posted_24h": 3, "daily_limit": 60}),
            Mock(status_code=200, headers={}, json=lambda: {"csrf": "example"}),
        ]
        session.post.return_value.status_code = 201
        session.post.return_value.json.return_value = {"id": "ad_1"}
        trade = {"offering": [101, 101], "asking_ids": [102], "asking_tags": [0], "offer_robux": 25}
        with patch.object(requests, "Session", return_value=nullcontext(session)):
            self.assertEqual(routility_ads.post_ad(
                trade, 272, {"example": "session"}, lambda: nullcontext(True)
            )[0], "posted")
        request = session.post.call_args.kwargs
        self.assertEqual(request["headers"]["X-CSRF-Token"], "example")
        self.assertFalse(request["allow_redirects"])
        self.assertEqual(request["json"]["offering"][:2], [{"asset_id": "101"}] * 2)
        self.assertEqual(request["json"]["offering"][2]["robux"], 25)
        self.assertEqual(request["json"]["looking_for"],
                         [{"asset_id": "102"}, {"type": "tag", "tag": "upgrade"}])

    def test_server_cooldown_prevents_post(self):
        deadline = time.time() + 120
        session = Mock()
        session.get.side_effect = [
            Mock(status_code=200, headers={}, json=lambda: {"roblox_id": "272"}),
            Mock(status_code=200, headers={}, json=lambda: {"next_post_at": deadline}),
        ]
        trade = {"offering": [101], "asking_ids": [102], "asking_tags": [], "offer_robux": 0}
        with patch.object(requests, "Session", return_value=nullcontext(session)):
            outcome, _, next_post = routility_ads.post_ad(
                trade, 272, {}, lambda: nullcontext(True))
        self.assertEqual(outcome, "cooldown")
        self.assertEqual(next_post, deadline)
        session.post.assert_not_called()

    def test_legacy_bundle_ids_are_canonicalized_without_losing_copies(self):
        row = {
            "id": "ad_2", "created_at": int(time.time()), "roblox_id": "272",
            "offering": [{"asset_id": "162200666"}] * 2,
            "looking_for": [{"asset_id": "102"}],
        }
        catalog = {"504989506044": ["Face", "", 100, -1, 100, -1, 0, 0, 0],
                   "102": ["Hat", "", 110, -1, 110, -1]}
        service = TradeAlertsService()
        with patch.object(routility_ads, "fetch_ads", return_value=[row]), patch.object(
            routility_ads, "bundle_item_ids", return_value={"504989506044": "162200666"}
        ), patch("core.catalog.get_catalog", return_value=catalog), patch(
            "core.catalog.bundle_ids", return_value={"504989506044"}
        ):
            trade, = service._scrape_routility()
        self.assertEqual([item["id"] for item in trade["offer_items"]], [504989506044] * 2)
        self.assertTrue(all(item["is_bundle"] for item in trade["offer_items"]))

    def test_poster_cooldown_does_not_delay_other_destination(self):
        service = AdPosterService()
        cfg = {"player_id": 272, "trade_loop": [
            {"offering": [101], "request_usd": 12.35},
            {"offering": [102]},
        ]}
        attempted = []

        def attempt(entry, posting, *_args, **_kwargs):
            attempted.append((posting["_provider"], entry["offering"]))
            if posting["_provider"] == "rolimons":
                service._stop_event.set()
                return "posted"
            service._routility_deadline = time.time() + 3600
            return "cooldown"

        with patch.object(service, "_cfg", return_value=cfg), patch(
            "core.config.ensure_ready", return_value={}
        ), patch.object(routility_ads, "load_session", return_value={"example": "cookie"}), patch(
            "services.ad_poster.load_item_names_cache"
        ), patch("services.ad_poster.fetch_item_names", return_value=(0, 0)), patch(
            "services.ad_poster.read_daily_count", return_value=0
        ), patch("services.ad_poster._load_state", return_value={"next_post_at": time.time() - 1}), patch(
            "services.ad_poster._save_state"
        ), patch("core.catalog.get_catalog", return_value={}), patch.object(
            service, "_post_one", side_effect=attempt
        ):
            service.run()
        self.assertEqual(attempted, [("routility", [101]), ("rolimons", [102])])
