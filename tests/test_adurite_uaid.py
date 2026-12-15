"""Synthetic Adurite listings, from public disclosure through deal delivery."""
import unittest
from unittest.mock import patch

import adurite_api as api
from core.config import _DEFAULTS
from services.adurite_deals import DealsService


UAID = "9007199254740993"  # A float round trip would link to the wrong copy.
HISTORY = f"https://www.rolimons.com/uaid/{UAID}"
ITEMS = {"101": {"name": "Sample", "value": 5000, "rap": 4400}}
PAY = {"card": True}
ROW = {"limited_id": 101, "numeric_price": 15, "seller_name": "fixture", "card": True}
PUBLIC = dict(ROW, public_uaid=UAID)
HIDDEN = dict(ROW, uaid=UAID, display_uaid=False)


class DisclosureTests(unittest.TestCase):
    def test_public_ids_keep_all_digits(self):
        for value in (1, UAID, int(UAID), "12345678901234567890"):
            with self.subTest(value=value):
                self.assertEqual(api.public_uaid({"public_uaid": value}), str(value))
                for flag in ("display_uaid", "show_uaid", "uaid_public", "is_uaid_public", "uaid_visible"):
                    self.assertEqual(api.public_uaid({"uaid": value, flag: True}), str(value))

    def test_privacy_indicators_override_public_fields(self):
        for flag in ("hide_uaid", "uaid_hidden", "uaid_private", "is_uaid_private"):
            with self.subTest(flag=flag):
                for private in (True, 1, "1", "true", "unknown", None, []):
                    self.assertIsNone(api.public_uaid({**PUBLIC, flag: private}))
                self.assertIsNone(api.public_uaid({"uaid": UAID, flag: False}))
                self.assertEqual(api.public_uaid({"uaid": UAID, "show_uaid": "1", flag: "0"}), UAID)

    def test_private_missing_or_conflicting_fields_stay_private(self):
        for row in (ROW, HIDDEN, dict(ROW, uaid=UAID),
                    dict(ROW, serial=1, option_id=2, listing_id=3, show_uaid=True),
                    dict(PUBLIC, display_uaid=False), dict(PUBLIC, uaid_public=0),
                    dict(PUBLIC, show_uaid="false"), dict(PUBLIC, show_uaid="unknown"),
                    dict(PUBLIC, uaid="1234", show_uaid=True),
                    dict(HIDDEN, show_uaid=True)):
            with self.subTest(row=row):
                self.assertIsNone(api.public_uaid(row))
                deal, = api.find_deals([row], ITEMS, 3, PAY)
                self.assertIsNone(deal.get("uaid"))
                self.assertNotIn(UAID, str(deal))
                self.assertEqual(api.find_deals([row], ITEMS, 3, PAY, public_uaid_only=True), [])

    def test_invalid_ids_cannot_form_links(self):
        for value in (None, False, True, 0, -1, 1.0, {}, [], "", "0", "012", "-1", "+1",
                      "1.0", "1e3", "１２３", "1\n", "42/../3", "42?x=1",
                      "42](https://example.test/)", "9" * 21, 10**20):
            with self.subTest(value=value):
                self.assertIsNone(api.public_uaid({"public_uaid": value}))
                self.assertIsNone(api.public_uaid({"uaid": value, "show_uaid": True}))
                self.assertIsNone(api.history_url(value))


class DealTests(unittest.TestCase):
    def test_filter_applies_before_cheapest_without_relaxing_other_limits(self):
        rows = [dict(HIDDEN, numeric_price=10), PUBLIC,
                dict(PUBLIC, numeric_price=9, card=False), dict(PUBLIC, numeric_price=16)]
        normal, = api.find_deals(rows, ITEMS, 3, PAY)
        self.assertEqual((normal["price"], normal.get("uaid")), (10, None))
        visible, = api.find_deals(rows, ITEMS, 3, PAY, public_uaid_only=True)
        self.assertEqual((visible["price"], visible["uaid"]), (15, UAID))
        self.assertEqual(api.find_deals(rows, ITEMS, 2.99, PAY, public_uaid_only=True), [])

    def test_public_copy_breaks_price_ties_in_either_order(self):
        for rows in ([HIDDEN, PUBLIC], [PUBLIC, HIDDEN]):
            deal, = api.find_deals(rows, ITEMS, 3, PAY)
            self.assertEqual(deal["uaid"], UAID)

    @patch("core.thumbs.fetch_thumbnails", return_value={"101": "https://fixture.test/item"})
    def test_history_is_separate_from_optional_helper_and_blacklist(self, thumbnails):
        public, = api.find_deals([PUBLIC], ITEMS, 3, PAY)
        private, = api.find_deals([HIDDEN], ITEMS, 3, PAY)
        for connected in (False, True):
            card = api._cv2_deal(public, helper_links=connected)["components"][0]["components"]
            self.assertIn(UAID, str(card[0]))
            buttons = card[-1]["components"]
            self.assertIn(HISTORY, [btn["url"] for btn in buttons])
            original = api._cv2_deal(private, helper_links=connected)["components"][0]["components"]
            self.assertNotIn(UAID, str(original))
            self.assertNotIn("/uaid/", str(original))
            self.assertEqual([b for b in buttons if b["url"] != HISTORY], original[-1]["components"])
            if not connected:
                self.assertEqual(buttons[0]["url"], "https://adurite.com/")


class PollTests(unittest.TestCase):
    def test_filter_is_opt_in_and_updates_without_restarting(self):
        self.assertIs(_DEFAULTS["adurite"]["public_uaid_only"], False)
        svc = DealsService()
        cfg = {"payment_toggles": PAY, "max_rate": 3}
        scans = []

        def next_scan(interval):
            scans.append((svc.status()["deals"], UAID in str(svc.log_tail())))
            cfg["public_uaid_only"] = True
            if len(scans) == 3:
                svc.stop()

        markets = [([HIDDEN], 0), ([HIDDEN], 0), ([PUBLIC], 0)]
        with patch("core.config.ensure_ready", return_value={"adurite": cfg}), \
             patch("services.adurite_deals.fetch_valued_items", return_value=ITEMS), \
             patch("services.adurite_deals.fetch_market", side_effect=markets), \
             patch.object(svc, "sleep", side_effect=next_scan):
            svc.run()
        self.assertEqual(scans, [(1, False), (1, False), (2, False)])
        self.assertEqual(svc.status()["errors"], 0)
        self.assertNotIn(UAID, str(svc.status()))

    @patch("services.adurite_deals.send_discord_alert", return_value=True)
    @patch("core.thumbs.fetch_thumbnails", return_value={"101": "https://fixture.test/item"})
    def test_same_price_replacement_without_listing_id_alerts_once_per_copy(self, thumbnails, send):
        svc = DealsService()
        ctx = svc._build_ctx({"payment_toggles": PAY, "channel_id": "test", "helper_auto": False},
                             {"app": {"bot_token": "test"}})
        for copy in (UAID, "9007199254740994"):
            rows = [dict(PUBLIC, public_uaid=copy)]
            sent, = svc._handle_market(rows, 0, ITEMS, ctx)
            self.assertNotIn(copy, str(svc.status()))
            self.assertNotIn(copy, str(svc.log_tail()))
            self.assertIn(sent["combo_key"], api.current_combos(rows))
            self.assertIn(f"/uaid/{copy}", str(send.call_args.kwargs["cv2"]))
            self.assertEqual(svc._handle_market(rows, 0, ITEMS, ctx), [])
        self.assertEqual(send.call_count, 2)


if __name__ == "__main__":
    unittest.main()
