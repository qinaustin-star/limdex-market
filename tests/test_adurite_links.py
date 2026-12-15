"""Exercise the actual alert producer with fixture listings only."""
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from adurite_api import adurite_link, current_combos, find_deals
from core.config import _DEFAULTS
from services.adurite_deals import DealsService

HOME = "https://adurite.com/"
ITEMS = {"101": {"name": "Hat & #1 + Blue", "value": 1000, "rap": 800}}
PAY = {"stripe": True}


def listing(price, **kwargs):
    return dict(limited_id=101, numeric_price=price, stripe=True, seller_name="fixture", **kwargs)


class AlertLinksTest(unittest.TestCase):
    def test_match_and_rate_use_the_same_cents_as_the_alert(self):
        rows = [listing("1.29"), listing(1.25), listing("1.26")]
        deal, = find_deals(rows, ITEMS, 1.25, PAY)
        self.assertEqual((deal["price"], deal["rate"]), (1.25, 1.25))
        self.assertEqual(len(current_combos(rows)), 3)
        self.assertIn(deal["combo_key"], current_combos([listing("1.250")]))
        self.assertEqual(find_deals(rows, ITEMS, 1.24, PAY), [])
        self.assertNotIn("listing=", adurite_link(deal, True))
        self.assertEqual(find_deals([listing(0.01)], ITEMS, 0.01, PAY)[0]["price"], 0.01)

    def test_malformed_prices_do_not_create_an_alert(self):
        for value in (None, False, True, 0, -2, "1.005", "nan", "inf", "12e2", "10000000000"):
            with self.subTest(value=value):
                self.assertEqual(find_deals([listing(value)], ITEMS, 1e15, PAY), [])

    @patch("core.extensions.connected")
    def test_automatic_links_require_a_live_connection(self, connected):
        self.assertIs(_DEFAULTS["adurite"]["helper_auto"], True)
        for opt_in, live in ((None, False), (True, False), (None, True), (False, True),
                             ("false", True), (True, True)):
            connected.return_value = live
            svc = DealsService()
            cfg = {"payment_toggles": PAY, "channel_id": "test"}
            if opt_in is not None:
                cfg["helper_auto"] = opt_in
            ctx = svc._build_ctx(cfg, {"app": {"bot_token": "test"}})
            rows = [listing("1.25", listing_id="exact_1")]
            with patch("core.thumbs.fetch_thumbnails", return_value={"101": "https://fixture.test/1"}), \
                    patch("services.adurite_deals.send_discord_alert", return_value=True) as send:
                self.assertEqual(len(svc._handle_market(rows, 0, ITEMS, ctx)), 1)
                self.assertEqual(svc._handle_market(rows, 0, ITEMS, ctx), [])
                self.assertEqual(send.call_count, 1)
                alert = send.call_args.kwargs["cv2"]["components"][0]["components"]
                self.assertIn("$1.25", str(alert))
                url = alert[-1]["components"][0]["url"]
                if not live or (opt_in is not None and opt_in is not True):
                    self.assertEqual(url, HOME)
                    continue
                link = urlsplit(url)
                self.assertEqual(link._replace(fragment="").geturl(), HOME)
                self.assertEqual(parse_qs(link.fragment, strict_parsing=True), {
                    "limdex": ["1"], "id": ["101"], "name": [ITEMS["101"]["name"]],
                    "kind": ["asset"], "cents": ["125"], "listing": ["exact_1"],
                })

    @patch("core.extensions.connected", return_value=True)
    def test_replaced_listing_at_the_same_price_gets_a_fresh_link(self, connected):
        for key in ("listing_id", "option_id"):
            svc = DealsService()
            ctx = svc._build_ctx({"channel_id": "test", "payment_toggles": PAY,
                                  "helper_auto": True}, {"app": {"bot_token": "test"}})
            with patch("core.thumbs.fetch_thumbnails", return_value={"101": "https://fixture.test/1"}), \
                    patch("services.adurite_deals.send_discord_alert", return_value=True) as send:
                for identity in ("first", "first", "second", "second"):
                    svc._handle_market([listing(1.25, **{key: identity})], 0, ITEMS, ctx)
                self.assertEqual(send.call_count, 2)
                self.assertIn("listing=second", str(send.call_args.kwargs["cv2"]))

    def test_invalid_intent_leaves_a_plain_link(self):
        deal = {"item_id": "101", "name": "Hat", "price": 10}
        for bad in ({"item_id": "0"}, {"item_id": "101#x"}, {"listing_id": "1&other=2"},
                    {"name": ""}, {"name": "\n"}, {"name": "A" * 121}, {"price": "2.555"},
                    {"name": "\U0001f496" * 100}):
            with self.subTest(bad=bad):
                self.assertEqual(adurite_link({**deal, **bad}, True), HOME)
