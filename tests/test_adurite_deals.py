"""Tests for Adurite market helpers and DealsService (no network)."""
import unittest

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
        catalog._CACHE = {"at": 0.0, "data": None}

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
                                         "rap": 900, "sniped": True})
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
        payload = aa.create_discord_payload(deal, 1.5, "123", "buyer")
        self.assertEqual(payload["content"], "<@123>")
        self.assertTrue(payload["embeds"][0]["title"].startswith("🎯"))
        no_mention = aa.create_discord_payload(deal)
        self.assertNotIn("content", no_mention)


class TestServiceHandle(unittest.TestCase):
    def test_no_webhook_logs_and_dedups_current_cycle(self):
        svc = deals.DealsService()
        valued = {"101": {"name": "Target", "value": 1000, "rap": 900,
                          "sniped": False}}
        listing = {"limited_id": 101, "numeric_price": 5,
                   "seller_name": "seller", "stripe": True, "alias": ""}
        ctx = {"webhook": "", "user_id": "", "max_rate": 10.0,
               "toggles": {"stripe": True}}
        self.assertEqual(len(svc._handle_market([listing], 1.0, valued, ctx)), 1)
        self.assertEqual(svc._handle_market([listing], 1.0, valued, ctx), [])
        self.assertEqual(svc.status()["deals"], 1)
        self.assertIn("no webhook", svc.log_tail(2)[0])
        svc._handle_market([], 1.0, valued, ctx)
        self.assertEqual(len(svc._handle_market([listing], 1.0, valued, ctx)), 1)


if __name__ == "__main__":
    unittest.main()
