"""Tests for trade-loop resolvers + missing-id detection (no network)."""
import unittest

from services import ad_poster as ap


def _inv(*rows):
    """(asset_id, value, rap, on_hold) -> raw collectible rows."""
    return [{"assetId": a, "isOnHold": bool(h)} for a, _, _, h in rows]


CATALOG = {
    "1": ["Low", "x", 100, 500, "y", False],
    "2": ["Mid", "x", 200, 800, "y", False],
    "3": ["High", "x", 50, 800, "y", False],   # value tie with 2, lower rap
    "4": ["Top", "x", 900, 5000, "y", False],
    "5": ["Held Star", "x", 9999, 99999, "y", False],
}


class TestTop4(unittest.TestCase):
    ROWS = _inv((1, 0, 0, False), (2, 0, 0, False), (3, 0, 0, False),
                (4, 0, 0, False), (5, 0, 0, True))

    def test_value_desc_rap_tiebreak(self):
        out = ap.build_preset_offering("top4", self.ROWS, CATALOG, True)
        # 4 first; 2 beats 3 on the 800-value tie via rap; held 5 excluded
        self.assertEqual(out, [4, 2, 3, 1])

    def test_hold_included_when_not_excluded(self):
        out = ap.build_preset_offering("top4", self.ROWS, CATALOG, False)
        self.assertEqual(out, [5, 4, 2, 3])

    def test_copies_count(self):
        rows = _inv((4, 0, 0, False), (4, 0, 0, False), (1, 0, 0, False))
        self.assertEqual(ap.build_preset_offering("top4", rows, CATALOG, True),
                         [4, 4, 1])

    def test_unknown_kind(self):
        with self.assertRaises(ValueError):
            ap.build_preset_offering("top99", self.ROWS, CATALOG, True)


class TestRandom4(unittest.TestCase):
    def test_no_dup_without_two_copies(self):
        rows = _inv((1, 0, 0, False), (2, 0, 0, False), (3, 0, 0, False),
                    (4, 0, 0, False))
        for _ in range(20):
            out = ap.build_preset_offering("random4", rows, CATALOG, True)
            self.assertEqual(len(out), 4)
            self.assertEqual(len(set(out)), 4)

    def test_dup_allowed_with_two_copies(self):
        rows = _inv((1, 0, 0, False), (1, 0, 0, False))
        seen_dup = False
        for _ in range(30):
            out = ap.build_preset_offering("random4", rows, CATALOG, True)
            self.assertEqual(len(out), 2)
            seen_dup = seen_dup or len(set(out)) == 1
        self.assertTrue(seen_dup)

    def test_hold_respected(self):
        rows = _inv((1, 0, 0, False), (9, 0, 0, True))
        for _ in range(10):
            out = ap.build_preset_offering("random4", rows, CATALOG, True)
            self.assertNotIn(9, out)
        out = ap.build_preset_offering("random4", rows, CATALOG, False)
        self.assertIn(9, out)


class TestCustom(unittest.TestCase):
    def test_fixed_held_bypass_but_random_respects(self):
        rows = _inv((1, 0, 0, True), (2, 0, 0, False), (3, 0, 0, True))
        out = ap.resolve_custom_offering([1, "__RANDOM__"], rows, True)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0], 1)          # fixed held posts anyway
        self.assertEqual(out[1], 2)          # random slot skips held 3
        out = ap.resolve_custom_offering([1, "__RANDOM__"], rows, False)
        self.assertEqual(out[0], 1)
        self.assertIn(out[1], (2, 3))

    def test_slot_order_preserved(self):
        rows = _inv((1, 0, 0, False), (2, 0, 0, False))
        out = ap.resolve_custom_offering(["__RANDOM__", 1], rows, True)
        self.assertEqual(out[1], 1)
        self.assertIn(out[0], (1, 2))

    def test_missing_fixed_returns_none(self):
        rows = _inv((1, 0, 0, False))
        self.assertIsNone(ap.resolve_custom_offering([1, 2], rows, True))
        self.assertIsNone(ap.resolve_custom_offering([1, 1], rows, True))

    def test_entry_dispatch(self):
        rows = _inv((1, 0, 0, False), (2, 0, 0, False))
        out = ap.entry_offering({"kind": "custom", "offering": [1]}, rows,
                                CATALOG, True)
        self.assertEqual(out, [1])
        out = ap.entry_offering({"kind": "top4"}, rows, CATALOG, True)
        self.assertEqual(out, [2, 1])


class TestMissing(unittest.TestCase):
    def test_flags_only_custom_fixed(self):
        loop = [{"kind": "top4", "offer_robux": 0},
                {"kind": "custom", "offering": [101, "__RANDOM__"],
                 "asking_ids": [202, 303]},
                {"kind": "random4", "offer_robux": 10}]
        out = ap.loop_missing_ids(loop, ["101", "202"])
        self.assertEqual(out, {1: ["303"]})

    def test_empty_when_all_owned(self):
        loop = [{"kind": "custom", "offering": [101], "asking_ids": []}]
        self.assertEqual(ap.loop_missing_ids(loop, ["101"]), {})


if __name__ == "__main__":
    unittest.main()
