"""Tests for Adurite market helpers and DealsService (no network)."""
import unittest
from unittest import mock

import adurite_api as aa
from core import catalog
from services import adurite_deals as deals


class _Resp:
    def __init__(self, payload=None, status=200, ok=True):
        self._payload = payload or {}
        self.status_code = status
        self.ok = ok

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class TestValuedItems(unittest.TestCase):
    DETAILS = {
        "101": ["Target", "x", 900, 1000, "y", False],
        "102": ["Other", "x", 500, 600, "y", False],
        "103": ["RAP-only", "x", 1200, 0, "y", False],
        "bad": "nope",
    }

    def setUp(self):
        # fetch_valued_items reads core.catalog's shared cache: clear it so
        # each test actually exercises its own payload.
        catalog._CACHE = {"at": 0.0, "data": None, "bundles": None}

    tearDown = setUp

    def test_shares_catalog_cache(self):
        calls = []

        def counted(*a, **k):
            calls.append(1)
            return _Resp({"assets": self.DETAILS, "bundles": {}})

        first = aa.fetch_valued_items(fetcher=counted, snipe_mode=False,
                                      min_value=700, max_value=1100)
        second = aa.fetch_valued_items(fetcher=counted, snipe_mode=False,
                                       min_value=700, max_value=1100)
        self.assertEqual(len(calls), 1, "itemdetails should be fetched once")
        self.assertEqual(first, second)

    def test_snipe_keeps_targets_and_rap_fallback(self):
        valued = aa.fetch_valued_items(
            fetcher=lambda *a, **k: _Resp({"assets": self.DETAILS, "bundles": {}}),
            snipe_mode=True, snipe_ids=["101", "103"])
        self.assertEqual(valued["101"], {"name": "Target", "value": 1000,
                                         "rap": 900, "sniped": True,
                                         "is_bundle": False})
        self.assertEqual(valued["103"]["value"], None)
        self.assertEqual(valued["103"]["rap"], 1200)
        self.assertNotIn("102", valued)
        self.assertNotIn("bad", valued)

    def test_range_mode_filters_by_value(self):
        valued = aa.fetch_valued_items(
            fetcher=lambda *a, **k: _Resp({"assets": self.DETAILS, "bundles": {}}),
            snipe_mode=False, min_value=700, max_value=1100)
        self.assertIn("101", valued)
        self.assertNotIn("102", valued)
        self.assertNotIn("103", valued)


class TestMarket(unittest.TestCase):
    def test_retries_429_then_returns_listings(self):
        listing = {"limited_id": 101, "numeric_price": 5, "seller_name": "s"}
        calls = {"sleeps": []}
        responses = [_Resp(status=429, ok=False),
                     _Resp({"funds": {"rate": 1.5},
                            "items": {"items": {"a": listing}}})]

        def fake_get(*args, **kwargs):
            return responses.pop(0)

        result = aa.fetch_market(fetcher=fake_get,
                                 sleep=lambda s: calls["sleeps"].append(s))
        self.assertEqual(result, ([listing], 1.5))
        self.assertEqual(calls["sleeps"], [2])

    def test_returns_none_after_max_retries(self):
        result = aa.fetch_market(
            fetcher=lambda *a, **k: _Resp(status=500, ok=False),
            max_retries=2, sleep=lambda s: None)
        self.assertIsNone(result)

    def test_stop_request_aborts_retries_immediately(self):
        calls = []

        def fake_get(*a, **k):
            calls.append(1)
            return _Resp(status=500, ok=False)

        result = aa.fetch_market(fetcher=fake_get, max_retries=5,
                                 sleep=lambda s: True)
        self.assertIsNone(result)
        self.assertEqual(len(calls), 1)


class TestDeals(unittest.TestCase):
    VALUED = {
        "101": {"name": "Target", "value": 1000, "rap": 900, "sniped": True},
        "103": {"name": "RAP-only", "value": None, "rap": 1200, "sniped": True},
    }
    TOGGLES = {"stripe": True, "paypal": False, "card": False,
               "applepay": False, "aduritepay": False}

    def _listing(self, item, price, seller="seller", stripe=True):
        return {"limited_id": item, "numeric_price": price,
                "seller_name": seller, "stripe": stripe, "alias": ""}

    def test_keeps_cheapest_payment_enabled_listing(self):
        listings = [self._listing(101, 8, "a"), self._listing(101, 5, "b"),
                    self._listing(101, 50, "c")]
        (deal,) = aa.find_deals(listings, self.VALUED, 10.0, self.TOGGLES)
        self.assertEqual(deal["price"], 5)
        self.assertEqual(deal["payment_labels"], ["Stripe"])
        self.assertAlmostEqual(deal["rate"], 5.0)

    def test_skips_rate_and_payment_mismatches(self):
        listings = [self._listing(101, 20),  # $20/1k above the $10 cap
                    {"limited_id": 101, "numeric_price": 5,
                     "seller_name": "paypal-only", "paypal": True}]
        self.assertEqual(aa.find_deals(listings, self.VALUED, 10.0,
                                       self.TOGGLES), [])

    def test_rap_basis_when_value_missing(self):
        (deal,) = aa.find_deals([self._listing(103, 6)], self.VALUED, 10.0,
                                self.TOGGLES)
        self.assertEqual(deal["rate_basis"], "RAP")
        self.assertAlmostEqual(deal["rate"], 5.0)

    def test_payload_mentions_and_titles_snipes(self):
        (deal,) = aa.find_deals([self._listing(101, 5)], self.VALUED, 10.0,
                                self.TOGGLES)
        with mock.patch("core.thumbs.fetch_thumbnails",
                        return_value={"101": "https://img/t.png"}):
            payload = aa._cv2_deal(deal, 1.5, "123")
            self.assertEqual(payload["allowed_mentions"]["users"], ["123"])
            self.assertEqual(payload["flags"], 32768)
            no_mention = aa._cv2_deal(deal, 1.5)
            self.assertEqual(no_mention["allowed_mentions"]["users"], [])


class TestValuedRetry(unittest.TestCase):
    def test_blip_then_success(self):
        svc = deals.DealsService()
        ctx = {"snipe_mode": False, "snipe_ids": [], "blacklist": []}
        good = {"101": {"name": "T", "value": 1000, "rap": 900,
                        "sniped": False}}
        with mock.patch.object(deals, "fetch_valued_items",
                               side_effect=[RuntimeError("blip"), good]), \
             mock.patch.object(svc, "sleep", return_value=False):
            self.assertEqual(svc._load_valued(ctx, None, None), good)

    def test_gives_up_after_three(self):
        svc = deals.DealsService()
        ctx = {"snipe_mode": False, "snipe_ids": [], "blacklist": []}
        with mock.patch.object(deals, "fetch_valued_items",
                               side_effect=RuntimeError("down")), \
             mock.patch.object(svc, "sleep", return_value=False):
            self.assertIsNone(svc._load_valued(ctx, None, None))

    def test_ctx_rebuilds_from_config(self):
        svc = deals.DealsService()
        cfg = {"max_rate": "5", "payment_toggles": {"stripe": True},
               "snipe_mode": False, "snipe_item_ids": ["101"],
               "poll_interval": 3}
        shared = {"app": {"webhook_url": "hook", "discord_user_id": "7"}}
        ctx = svc._build_ctx(cfg, shared)
        self.assertEqual(ctx["max_rate"], 5.0)
        self.assertNotIn("webhook", ctx)
        self.assertEqual(ctx["user_id"], "7")
        self.assertEqual(ctx["snipe_ids"], ["101"])
        self.assertEqual(ctx["interval"], 3.0)


class TestServiceHandle(unittest.TestCase):
    def test_no_webhook_logs_and_dedups_current_cycle(self):
        svc = deals.DealsService()
        valued = {"101": {"name": "Target", "value": 1000, "rap": 900,
                          "sniped": False}}
        listing = {"limited_id": 101, "numeric_price": 5,
                   "seller_name": "seller", "stripe": True, "alias": ""}
        ctx = {"bot_token": "", "bot_channel": "", "user_id": "",
               "max_rate": 10.0, "toggles": {"stripe": True},
               "ping_wanted": False, "ping_generic": False}
        # missing bot credentials: logged skip, not delivered, not deduped -
        # the same listing is retried next cycle
        self.assertEqual(svc._handle_market([listing], 1.0, valued, ctx), [])
        self.assertTrue(any("no bot token/channel" in l
                            for l in svc.log_tail(5)))
        self.assertEqual(svc._handle_market([listing], 1.0, valued, ctx), [])
        ctx["bot_token"] = "t"
        ctx["bot_channel"] = "c"
        with mock.patch.object(deals, "_cv2_deal", return_value={}), \
             mock.patch.object(deals, "send_discord_alert", return_value=True):
            self.assertEqual(len(svc._handle_market([listing], 1.0, valued, ctx)), 1)
            self.assertEqual(svc._handle_market([listing], 1.0, valued, ctx), [])
        # found-deals stat counts each cycle's qualifying deals; only the
        # delivered send counts as an alert
        self.assertEqual(svc.status()["deals"], 3)
        self.assertEqual(svc.status()["alerts"], 1)


if __name__ == "__main__":
    unittest.main()
