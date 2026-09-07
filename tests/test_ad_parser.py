"""Tests for Ad Poster parsing + offer resolution (no network)."""
import unittest

from services.ad_poster import parse_item_ids, parse_trades, resolve_offer_items


class TestParseItemIds(unittest.TestCase):
    def test_basic_and_robux(self):
        ids, robux = parse_item_ids("123, 456, robux 500")
        self.assertEqual(ids, [123, 456])
        self.assertEqual(robux, 500)

    def test_quantity_capped_at_10(self):
        ids, _ = parse_item_ids("42 x 25")
        self.assertEqual(ids, [42] * 10)

    def test_random_placeholder(self):
        ids, _ = parse_item_ids("random, random x 2")
        self.assertEqual(ids, ["__RANDOM__", "__RANDOM__", "__RANDOM__"])

    def test_garbage_ignored(self):
        ids, robux = parse_item_ids("abc, robux xx, , 7")
        self.assertEqual(ids, [7])
        self.assertEqual(robux, 0)

    def test_empty(self):
        self.assertEqual(parse_item_ids(""), ([], 0))
        self.assertEqual(parse_item_ids(None), ([], 0))


class TestParseTrades(unittest.TestCase):
    def test_tsv_rows(self):
        tsv = ("Trade Ad Name\tOffering\tAsking\n"
               "My Ad\t111 x 2, robux 50\tupgrade, 222\n"
               "Second\t333\twishlist, downgrade\n")
        trades = parse_trades(tsv)
        self.assertEqual(len(trades), 2)
        t = trades[0]
        self.assertEqual(t["name"], "My Ad")
        self.assertEqual(t["offering"], [111, 111])
        self.assertEqual(t["offer_robux"], 50)
        self.assertEqual(t["asking_ids"], [222])
        self.assertEqual(t["asking_tags"], [0])  # upgrade
        self.assertEqual(trades[1]["asking_tags"], [5, 1])  # wishlist, downgrade

    def test_cap_four_items(self):
        tsv = ("Trade Ad Name\tOffering\tAsking\n"
               "Ad\t1, 2, 3, 4, 5, 6\t9\n")
        trades = parse_trades(tsv)
        self.assertEqual(trades[0]["offering"], [1, 2, 3, 4])


class TestResolveOfferItems(unittest.TestCase):
    def _inv(self, *pairs):
        return [{"assetId": a, "isOnHold": bool(h)} for a, h in pairs]

    def test_fixed_items_validated(self):
        inv = self._inv((10, False), (10, False), (20, True))
        out = resolve_offer_items([10, 10], inv)
        self.assertEqual(out, [10, 10])
        # not enough off-hold copies
        self.assertIsNone(resolve_offer_items([10, 10, 10], inv))
        # 20 is on hold -> skip
        self.assertIsNone(resolve_offer_items([20], inv))

    def test_random_fills_from_pool(self):
        inv = self._inv((1, False), (1, False), (2, False), (3, True))
        out = resolve_offer_items(["__RANDOM__", "__RANDOM__"], inv)
        self.assertEqual(len(out), 2)
        self.assertTrue(set(out).issubset({1, 2}))  # 3 is held - never picked
        # fixed 1 consumes one copy; random slot fills from {1, 2}
        out = resolve_offer_items([1, "__RANDOM__"], inv)
        self.assertEqual(len(out), 2)
        self.assertIn(1, out)

    def test_random_empty_pool(self):
        out = resolve_offer_items(["__RANDOM__"], self._inv((1, True)))
        self.assertEqual(out, [])


if __name__ == "__main__":
    unittest.main()
