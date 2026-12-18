"""Rolimon's v2 contracts, with neither application state nor network access."""
from copy import deepcopy
import json
import unittest
from unittest import mock

import requests

from core import catalog, rate_limits
from services import trade_alerter as alerts, ad_poster


CROWN = {"item_id": 10159600649, "item_type": 1}
FACE = {"item_id": 158380697314856, "item_type": 2}
AD = {"id": 123456, "created_at": 1797544878, "player_id": 262672,
      "player_name": "ExamplePlayer", "offer": {"items": [CROWN, CROWN], "robux": 100},
      "request": {"items": [FACE], "tags": ["upgrade"]}}
ITEMS = {"assets": {"10159600649": ["8-Bit Royal Crown", "", 1000, 1200, 1200, 4, 0, -1, 0]},
         "bundles": {"158380697314856": ["Super Super Happy Face", "SSHF", 9200, -1, 9200, 1, 0, 1, 0]}}


class RecentAdTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(catalog._CACHE, data=None, bundles=None, at=0))
        self.enterContext(mock.patch.dict(rate_limits._deadlines, {}, clear=True))
        self.enterContext(mock.patch("core.config.ensure_ready", return_value={"app": {}}))
        self.service = alerts.TradeAlertsService()
        self.rows = [deepcopy(AD)]
        self.items = deepcopy(ITEMS)
        self.calls = []

        def send(session, request, **opts):
            self.assertFalse(session.trust_env)
            self.assertFalse(opts["allow_redirects"])
            self.assertTrue(opts["verify"])
            self.assertEqual(request.method, "GET")
            self.assertNotIn("Cookie", request.headers)
            self.assertNotIn("Authorization", request.headers)
            self.assertTrue(request.headers["User-Agent"].startswith("Limdex-Market/"))
            self.calls.append(request.url)
            response = requests.Response()
            response.status_code = 200
            response._content = json.dumps({
                "https://api.rolimons.com/tradeads/v2/getrecentads": {"trade_ads": self.rows},
                "https://api.rolimons.com/items/v3/itemdetails": self.items,
            }[request.url]).encode()
            return response

        self.enterContext(mock.patch.object(requests.Session, "send", send))

    def test_exact_example_and_warm_catalog(self):
        trade, = self.service.scrape()
        self.assertEqual((trade["id"], trade["timestamp"], trade["player_id"], trade["player_name"]),
                         (123456, 1797544878, 262672, "ExamplePlayer"))
        self.assertEqual([i["id"] for i in trade["offer_items"]], [10159600649] * 2)
        self.assertEqual((trade["offer_robux"], trade["offer_value"], trade["offer_rap"]), (100, 2400, 2000))
        self.assertFalse(trade["offer_items"][0]["is_projected"])
        face, = trade["request_items"]
        self.assertTrue(face["is_bundle"] and face["is_projected"])
        self.assertEqual((face["id"], face["thumbnail_id"], face["value"]),
                         (158380697314856, 158380697314856, 9200))
        self.assertEqual(trade["request_tags"], ["Upgrade"])
        self.assertEqual(alerts.analyze_trade(trade, 0)["value_difference"], -6730)
        self.rows[0]["request"]["tags"] = ["adds"]
        again, = self.service.scrape()
        self.assertTrue(again["requesting_adds"])
        self.assertEqual(self.calls, [alerts.TRADES_URL, catalog.ITEMDETAILS_URL, alerts.TRADES_URL])

    def test_empty_and_tag_only(self):
        self.rows.clear()
        self.assertEqual(self.service.scrape(), [])
        self.assertEqual(self.calls, [alerts.TRADES_URL])
        self.rows.append(dict(AD, request={"items": [], "tags": ["upgrade"]}))
        self.assertEqual(self.service.scrape(), [])
        self.assertNotIn("data_warning", self.service._stats)

    def test_reject_non_v2_rows_but_keep_valid_ads(self):
        self.rows.extend([[], dict(AD, created_at=1797544878000), dict(AD, player_id=True),
                          dict(AD, offer={"items": [10159600649]}),
                          dict(AD, offer={"items": [CROWN], "robux": -1}),
                          dict(AD, request={"items": [FACE], "tags": [5]}),
                          dict(AD, request={"items": [FACE] * 4, "tags": ["adds"]})])
        for kind in (True, "2", 3, None):
            self.rows.append(dict(AD, request={"items": [dict(FACE, item_type=kind)]}))
        self.assertEqual(len(self.service.scrape()), 1)
        self.assertEqual(self.service._stats["malformed"], len(self.rows) - 1)

    def test_asset_and_bundle_with_same_number_never_cross_value(self):
        self.items["assets"]["158380697314856"] = self.items["assets"]["10159600649"]
        self.assertEqual(self.service.scrape(), [])
        self.assertIn("data_warning", self.service._stats)

    def test_small_item_ids_are_never_legacy_tag_numbers(self):
        self.items["assets"]["5"] = self.items["assets"]["10159600649"]
        self.rows[0]["request"] = {"items": [{"item_id": 5, "item_type": 1}]}
        trade, = self.service.scrape()
        self.assertFalse(trade["request_items"][0]["is_tag"])
        self.assertEqual(trade["request_value"], 1200)

    def test_mismatched_asset_type_warns(self):
        self.rows[0]["request"]["items"] = [dict(FACE, item_type=1)]
        self.assertEqual(self.service.scrape(), [])
        self.assertIn("data_warning", self.service._stats)

    def test_explicit_catalog_error_does_not_poison_next_scan(self):
        self.items = {"success": False}
        with self.assertRaises(alerts.ScrapeError):
            self.service.scrape()
        self.assertIsNone(catalog._CACHE["data"])
        self.items = ITEMS
        self.assertEqual(len(self.service.scrape()), 1)
        self.assertNotIn("data_warning", self.service._stats)

    def test_provider_disabled_or_changed_during_lookup(self):
        service = ad_poster.AdPosterService()
        entry = {"kind": "custom", "offering": [10159600649], "asking_tags": [0], "asking_ids": []}
        copies = [{"asset_id": "10159600649", "is_on_hold": False, "is_bundle": False}]
        for config in ({"rolimons_enabled": False}, {"player_id": 111}, None):
            with (self.subTest(config=config), mock.patch("core.inventory.fetch_collectibles", return_value=copies),
                  mock.patch.object(service, "_cfg", return_value=dict(config or {}, trade_loop=[entry]),
                                    side_effect=OSError() if config is None else None),
                  mock.patch.object(ad_poster, "post_trade_ad") as post):
                self.assertEqual(service._post_one(entry, {}, 262672, "fixture", "", ITEMS["assets"]), "skip")
                post.assert_not_called()
