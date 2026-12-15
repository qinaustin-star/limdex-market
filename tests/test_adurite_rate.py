"""Exercise the Adurite ceiling even when a caller skips the settings API."""
import unittest

from adurite_api import find_deals


class AduriteRateTests(unittest.TestCase):
    def test_ceiling_applies_before_rounding_on_value_and_rap(self):
        # At 1M value a one-cent excess looks like $10.0000 in the alert.
        row = {"limited_id": 1, "numeric_price": 10000, "card": True}
        for basis in ("value", "rap"):
            with self.subTest(basis=basis):
                items = {"1": {basis: 1_000_000, "sniped": basis == "rap"}}
                deals = find_deals([row], items, 15, {"card": True})
                self.assertEqual([d["rate"] for d in deals], [10])
                above = dict(row, numeric_price=10000.01)
                self.assertEqual(find_deals([above], items, 15, {"card": True}), [])

    def test_invalid_limits_never_enable_deals(self):
        row = {"limited_id": 1, "numeric_price": 1, "card": True}
        for invalid in (True, 0, None, "bad", float("nan"), float("inf"), -1):
            with self.subTest(rate=invalid):
                self.assertEqual(find_deals([row], {"1": {"value": 1000}}, invalid, {"card": True}), [])
