import time
import unittest
from collections import Counter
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

    def test_value_filters_add_the_cash_equivalent_in_each_source(self):
        catalog = {"101": ["Crown", "", 100, 30000, 30000, 0],
                   "102": ["Hat", "", 110, 25000, 25000, 0]}
        row = ["cash", 1, 272, "trader", {"items": [101], "usd": 10},
               {"items": [102], "usd": 5}]
        trade, = process_trade_ads([row], catalog, source="routility")
        service = TradeAlertsService()
        ctx = service._build_ctx({
            "inventory_ids": ["102"], "wanted_ids": ["101"], "channel_id": "channel",
            "usd_per_1000_robux": 5,
            "item_value_filters": {
                "102": {"basis": "rolimons_value", "min": 32000, "max": 32000},
                "101": {"basis": "routility_value", "min": 22000, "max": 22000},
            },
        }, {"app": {"bot_token": "token"}})
        ctx["prices"] = {"101": {"routility_value": 29000}, "102": {"routility_value": 21000}}
        self.assertIsNone(_item_range_error(trade, ctx))
        self.assertEqual(_item_range_error(trade, dict(ctx, usd_per_1000_robux=None)),
                         "missing USD per 1,000 Robux")
        with patch("services.trade_alerter.send_trade_alert", return_value=True) as send, \
             patch.object(service, "_save_routility_seen"):
            self.assertTrue(service._handle_trade(trade, ctx))
        priced, analysis = send.call_args.args[2:4]
        self.assertEqual((priced["offer_value"], priced["request_value"]), (32000, 26000))
        self.assertEqual((priced["offer_usd"], priced["request_usd"]), (10, 5))
        self.assertEqual(analysis["profit"], 6000)

    def test_blank_rate_only_skips_alerts_that_need_conversion(self):
        catalog = {"101": ["Crown", "", 100, 200, 200, 0],
                   "102": ["Hat", "", 110, 110, 110, 0]}
        row = ["cash", 1, 272, "trader", {"items": [101], "usd": 10}, {"items": [102]}]
        trade, = process_trade_ads([row], catalog, source="routility")
        service = TradeAlertsService()
        ctx = service._build_ctx({
            "wanted_ids": ["101"], "channel_id": "channel", "usd_per_1000_robux": "",
        }, {"app": {"bot_token": "token"}})
        ctx["prices"] = {"101": {"routility_usd": 40}, "102": {"routility_usd": 20}}
        with patch("services.trade_alerter.send_trade_alert", return_value=True) as send, \
             patch.object(service, "_save_routility_seen"):
            skips = Counter()
            self.assertFalse(service._handle_trade(trade, ctx, skips))
            self.assertEqual(skips, {"missing USD per 1,000 Robux": 1})
            usd_ctx = dict(ctx, item_filters={"101": ("routility_usd", 20, 20)})
            self.assertFalse(service._handle_trade(dict(trade, offer_robux=1), usd_ctx, skips))
            self.assertEqual(skips, {"missing USD per 1,000 Robux": 2})
            send.assert_not_called()
            self.assertTrue(service._handle_trade(trade, usd_ctx, skips))
        priced = send.call_args.args[2]
        self.assertEqual((priced["offer_value"], priced["request_value"]), (50, 20))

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

    def test_exact_requested_robux_is_allowed_alongside_four_items(self):
        session = Mock()
        session.get.side_effect = [
            Mock(status_code=200, headers={}, json=lambda: {"roblox_id": "272"}),
            Mock(status_code=200, headers={}, json=lambda: {}),
            Mock(status_code=200, headers={}, json=lambda: {"csrf": "example"}),
        ]
        session.post.return_value = Mock(status_code=201, json=lambda: {"id": "exact"})
        trade = {"offering": [101], "asking_ids": [201, 202, 203, 204], "asking_tags": [],
                 "offer_robux": 0, "request_robux": 1500}
        with patch.object(requests, "Session", return_value=nullcontext(session)):
            self.assertEqual(routility_ads.post_ad(
                trade, 272, {"example": "session"}, lambda: nullcontext(True)
            )[0], "posted")
        payload = session.post.call_args.kwargs["json"]
        self.assertEqual(payload["offering"], [{"asset_id": "101"}])
        *items, slot = payload["looking_for"]
        self.assertEqual(items, [{"asset_id": str(item)} for item in trade["asking_ids"]])
        self.assertTrue(slot["asset_id"].startswith("robux-"))
        self.assertEqual(slot["robux"], 1500)

        row = dict(payload, id="exact", roblox_id="272", created_at=int(time.time()))
        for ad in (row, dict(row, looking_robux=1500)):
            parsed = routility_ads.normalize_ad(ad, {})
            self.assertEqual(parsed[5]["robux"], 1500)
            self.assertEqual(parsed[5]["items"], trade["asking_ids"])
        invalid = dict(row, looking_for=[dict(slot, robux=True)])
        self.assertIsNone(routility_ads.normalize_ad(invalid, {}))

    def test_poster_passes_exact_request_to_routility_only(self):
        service = AdPosterService()
        entry = {"kind": "custom", "offering": [101], "request_robux": 1500}
        catalog = {"101": ["Crown", "", 150, 200, 200, 0]}
        copies = [{"asset_id": "101", "is_on_hold": False}]
        with patch.object(service, "_cfg", return_value={"trade_loop": [entry]}), \
             patch.object(service, "_publish_inventory"), patch.object(service, "_notify_post") as notify, \
             patch("core.inventory.fetch_collectibles", return_value=copies), \
             patch.object(routility_ads, "post_ad", return_value=("posted", "", 0)) as route, \
             patch("services.ad_poster.bump_daily_count") as count, \
             patch("services.ad_poster.post_trade_ad") as rolimons:
            self.assertEqual(service._post_one(entry, {}, 272, "", "", catalog), "skip")
            route.assert_not_called()
            self.assertEqual(service._post_one(entry, {"_provider": "routility", "_session": {}},
                                               272, "", "", catalog), "posted")
        rolimons.assert_not_called()
        count.assert_called_once_with(provider="routility")
        self.assertEqual(route.call_args.args[0]["request_robux"], 1500)
        self.assertEqual(notify.call_args.args[0]["request_robux"], 1500)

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
        catalog = {"504989506044": ["Face", "", 100, -1, 100, 4, 0, 0, 0],
                   "102": ["Hat", "", 110, -1, 110, -1, 0, 1, 0]}
        service = TradeAlertsService()
        with patch.object(routility_ads, "fetch_ads", return_value=[row]), patch.object(
            routility_ads, "bundle_item_ids", return_value={"504989506044": "162200666"}
        ), patch("core.catalog.get_catalog", return_value=catalog), patch(
            "core.catalog.bundle_ids", return_value={"504989506044"}
        ):
            trade, = service._scrape_routility()
        self.assertEqual([item["id"] for item in trade["offer_items"]], [504989506044] * 2)
        self.assertTrue(all(item["is_bundle"] for item in trade["offer_items"]))
        self.assertFalse(any(item["is_projected"] for item in trade["offer_items"]))
        self.assertTrue(trade["request_items"][0]["is_projected"])

    def test_poster_cooldown_does_not_delay_other_destination(self):
        service = AdPosterService()
        cfg = {"player_id": 272, "trade_loop": [
            {"offering": [101], "request_usd": 12.35},
            {"offering": [103], "request_robux": 1500},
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
        self.assertCountEqual(attempted, [("routility", [101]), ("rolimons", [102])])

    def test_poster_schedules_each_site_with_its_own_delay(self):
        service = AdPosterService()
        cfg = {
            "player_id": 272, "delay_minutes": 19, "routility_delay_minutes": 46,
            "trade_loops": {"rolimons": [{"offering": [101]}],
                            "routility": [{"offering": [102]}]},
        }
        now = 10_000

        def attempt(_entry, posting, *_args, **_kwargs):
            if posting["_provider"] == "routility":
                service._stop_event.set()
            return "posted"

        with (
            patch.object(time, "time", return_value=now),
            patch.object(service, "_cfg", return_value=cfg),
            patch.object(service, "_post_one", side_effect=attempt),
            patch("core.config.ensure_ready", return_value={}),
            patch.object(routility_ads, "load_session", return_value={"example": "cookie"}),
            patch("services.ad_poster.load_item_names_cache"),
            patch("services.ad_poster.fetch_item_names", return_value=(0, 0)),
            patch("services.ad_poster.read_daily_count", return_value=0),
            patch("services.ad_poster._load_state", return_value={}),
            patch("services.ad_poster._save_state") as save,
            patch("core.catalog.get_catalog", return_value={}),
        ):
            service.run()

        latest = save.call_args_list[-1].args[0]
        self.assertEqual(latest["next_post_at"], now + 19 * 60)
        self.assertEqual(latest["routility_next_post_at"], now + 46 * 60)
        self.assertEqual(service.status()["posted_by_provider"], {"rolimons": 1, "routility": 1})
        self.assertEqual(service.status()["provider_timers"], {
            "rolimons": now + 19 * 60, "routility": now + 46 * 60,
        })

    def test_live_added_routility_loop_uses_its_own_saved_deadline(self):
        service = AdPosterService()
        original = {"player_id": 272, "trade_loops": {"rolimons": [{"offering": [101]}], "routility": []}}
        edited = dict(original, trade_loops=dict(original["trade_loops"], routility=[{"offering": [102]}]))
        timers = []

        def wait(_seconds):
            timers.append(service.status()["provider_timers"])
            if len(timers) == 2:
                service._stop_event.set()

        with (
            patch.object(time, "time", return_value=1000),
            patch.object(service, "_cfg", side_effect=[original, edited, edited]),
            patch.object(service, "sleep", side_effect=wait),
            patch.object(service, "_post_one") as post,
            patch.object(routility_ads, "load_session", return_value={"example": "cookie"}),
            patch("services.ad_poster.load_item_names_cache"),
            patch("services.ad_poster.fetch_item_names", return_value=(0, 0)),
            patch("services.ad_poster.read_daily_count", return_value=0),
            patch("services.ad_poster._load_state", return_value={"next_post_at": 1200, "routility_next_post_at": 1211}),
            patch("core.config.ensure_ready", return_value={}),
        ):
            service.run()

        self.assertEqual(timers, [{"rolimons": 1200}, {"rolimons": 1200, "routility": 1211}])
        post.assert_not_called()

    def test_stop_before_send_does_not_set_a_delay_or_advance_the_loop(self):
        service = AdPosterService()
        first = {"offering": [101]}
        cfg = {"player_id": 272, "trade_loops": {
            "rolimons": [], "routility": [first, {"offering": [102]}],
        }}

        def attempt(*_args, **_kwargs):
            service._stop_event.set()
            return "posted" if service._post_one.call_count > 1 else "skip"

        with (
            patch.object(service, "_cfg", return_value=cfg),
            patch.object(service, "_post_one", side_effect=attempt) as post,
            patch("core.config.ensure_ready", return_value={}),
            patch.object(routility_ads, "load_session", return_value={"example": "cookie"}),
            patch("services.ad_poster.load_item_names_cache"),
            patch("services.ad_poster.fetch_item_names", return_value=(0, 0)),
            patch("services.ad_poster.read_daily_count", return_value=0),
            patch("services.ad_poster._load_state", return_value={}),
            patch("services.ad_poster._save_state") as save,
            patch("core.catalog.get_catalog", return_value={}),
        ):
            service.run()
            save.assert_not_called()
            self.assertEqual(service.status()["posted_by_provider"]["routility"], 0)
            service._stop_event.clear()
            service.run()

        self.assertEqual([call.args[0] for call in post.call_args_list], [first, first])
        save.assert_called_once()
        self.assertEqual(save.call_args.args[0]["routility_position"], 1)
        self.assertEqual(service.status()["posted_by_provider"]["routility"], 1)

    def test_poster_skips_idle_sites_and_picks_up_refilled_loop(self):
        service = AdPosterService()
        routility_only = {"offering": [101], "request_robux": 1500}
        regular = {"offering": [102]}
        active = {"player_id": 272, "trade_loops": {"rolimons": [], "routility": [routility_only]},
                  "roli_verification": "old"}
        empty = dict(active, trade_loops={"rolimons": [], "routility": []})
        refilled = dict(active, trade_loops={"rolimons": [regular], "routility": []}, roli_verification="new")
        attempted = []

        def attempt(entry, posting, *_args, **_kwargs):
            attempted.append((posting["_provider"], entry))
            if posting["_provider"] == "rolimons":
                service._stop_event.set()
            return "posted"

        def idle(seconds):
            self.assertEqual(seconds, 5)
            self.assertEqual(service._stats["loop_size"], 0)
            self.assertEqual(service._stats["provider_status"], "")
            self.assertNotIn("next_post_at", service._stats)

        with (
            patch.object(service, "_cfg", side_effect=[active, empty, empty, refilled, refilled]),
            patch.object(service, "_post_one", side_effect=attempt),
            patch.object(service, "sleep", side_effect=idle) as sleep,
            patch.object(routility_ads, "load_session", return_value={"example": "cookie"}) as session,
            patch("services.ad_poster.roli_verification_expiry", return_value=time.time() + 100) as expiry,
            patch("services.ad_poster._load_state", return_value={}),
            patch("services.ad_poster._save_state"),
            patch("services.ad_poster.read_daily_count", return_value=0),
            patch("services.ad_poster.load_item_names_cache"),
            patch("services.ad_poster.fetch_item_names", return_value=(0, 0)),
            patch("core.config.ensure_ready", return_value={}),
            patch("core.catalog.get_catalog", return_value={}),
        ):
            service.run()

        self.assertEqual(attempted, [("routility", routility_only), ("rolimons", regular)])
        self.assertEqual(sleep.call_count, 2)
        session.assert_called_once()
        expiry.assert_called_once_with("new")

    def test_editing_one_loop_does_not_reset_the_other_position(self):
        service = AdPosterService()
        original = {"player_id": 272, "routility_enabled": False,
                    "trade_loops": {"rolimons": [{"offering": [101]}, {"offering": [102]}],
                                    "routility": [{"offering": [103]}]}}
        edited = dict(original, trade_loops=dict(original["trade_loops"], routility=[{"offering": [104]}]))
        clock = [1000]
        attempted = []

        def attempt(entry, posting, *_args, **_kwargs):
            attempted.append((posting["_provider"], entry["offering"]))
            if len(attempted) == 2:
                service._stop_event.set()
            return "posted"

        def advance(_seconds):
            clock[0] += 2000

        with (
            patch.object(time, "time", side_effect=lambda: clock[0]),
            patch.object(service, "_cfg", side_effect=[original, edited, edited, edited]),
            patch.object(service, "_post_one", side_effect=attempt),
            patch.object(service, "sleep", side_effect=advance),
            patch("services.ad_poster.roli_verification_expiry", return_value=10000),
            patch("services.ad_poster._load_state", return_value={}),
            patch("services.ad_poster._save_state"),
            patch("services.ad_poster.read_daily_count", return_value=0),
            patch("services.ad_poster.load_item_names_cache"),
            patch("services.ad_poster.fetch_item_names", return_value=(0, 0)),
            patch("core.config.ensure_ready", return_value={}),
            patch("core.catalog.get_catalog", return_value={}),
        ):
            service.run()

        self.assertEqual(attempted, [("rolimons", [101]), ("rolimons", [102])])
