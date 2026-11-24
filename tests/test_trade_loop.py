"""Tests for trade-loop resolvers + missing-id detection (no network)."""
import json
import unittest
from unittest import mock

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

    def test_equal_score_keeps_inventory_order(self):
        out = ap.build_preset_offering("top4", self.ROWS, CATALOG, True)
        self.assertEqual(out, [4, 2, 3, 1])

    def test_equal_score_ignores_rap_gap(self):
        rows = _inv((3, 0, 0, False), (2, 0, 0, False), (4, 0, 0, False),
                    (1, 0, 0, False))
        self.assertEqual(ap.build_preset_offering("top4", rows, CATALOG, True),
                         [4, 3, 2, 1])

    def test_unvalued_falls_back_to_rap(self):
        records = [(1, 100, 500), (2, 1200, -1), (3, 9999, 1000),
                   (4, 700, 0), (5, 800, None), (6, 50, 600)]
        catalog = {str(i): ["N%d" % i, "x", rap, value, "y", False]
                   for i, rap, value in records}
        rows = _inv(*[(i, 0, 0, False) for i, _, _ in records])
        self.assertEqual(ap.build_preset_offering("top4", rows, catalog, True),
                         [2, 3, 5, 4])

    def test_valued_and_unvalued_tie_keeps_order(self):
        records = [(1, 1000, -1), (2, 20, 1000), (3, 9999, 1000)]
        catalog = {str(i): ["N%d" % i, "x", rap, value, "y", False]
                   for i, rap, value in records}
        rows = _inv(*[(i, 0, 0, False) for i, _, _ in records])
        self.assertEqual(ap.build_preset_offering("top4", rows, catalog, True),
                         [1, 2, 3])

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
    def test_flags_only_offered_fixed(self):
        loop = [{"kind": "top4", "offer_robux": 0},
                {"kind": "custom", "offering": [101, "__RANDOM__"],
                 "asking_ids": [202, 303]},
                {"kind": "random4", "offer_robux": 10}]
        # 202 owned, 303 not — but asking ids never flag (things you ask for
        # are normally not owned)
        out = ap.loop_missing_ids(loop, ["101", "202"])
        self.assertEqual(out, {})

    def test_missing_offered_still_flags(self):
        loop = [{"kind": "custom", "offering": [101, 999], "asking_ids": []}]
        self.assertEqual(ap.loop_missing_ids(loop, ["101"]), {0: ["999"]})

    def test_empty_when_all_owned(self):
        loop = [{"kind": "custom", "offering": [101], "asking_ids": []}]
        self.assertEqual(ap.loop_missing_ids(loop, ["101"]), {})


class TestSafeDelay(unittest.TestCase):
    def test_floors_at_15(self):
        self.assertEqual(ap._safe_delay({"delay_minutes": 5}), 15)
        self.assertEqual(ap._safe_delay({"delay_minutes": 0}), 15)

    def test_garbage_falls_back(self):
        self.assertEqual(ap._safe_delay({"delay_minutes": "abc"}), 15)
        self.assertEqual(ap._safe_delay({"delay_minutes": [1]}), 15)
        self.assertEqual(ap._safe_delay({}), 15)
        self.assertEqual(ap._safe_delay(None), 15)

    def test_sane_values_pass(self):
        self.assertEqual(ap._safe_delay({"delay_minutes": 30}), 30)
        self.assertEqual(ap._safe_delay({"delay_minutes": "45"}), 45)


class TestLoopResume(unittest.TestCase):
    def test_resume_position_only_applies_to_the_same_loop(self):
        loop = [{"offering": [1]}, {"offering": [2]}]
        for signature, expected_position in ((json.dumps(loop, sort_keys=True), 1),
                                             (json.dumps(loop[::-1], sort_keys=True), 0),
                                             (None, 0)):
            with self.subTest(signature=signature):
                service = ap.AdPosterService()
                saved = {"loop_signature": signature, "rolimons_position": 1}
                with (
                    mock.patch.object(service, "_cfg", return_value={"player_id": 7, "trade_loop": loop}),
                    mock.patch.object(service, "_post_one", return_value="posted") as post,
                    mock.patch.object(service, "_sleep_until", side_effect=lambda _: service._stop_event.set()),
                    mock.patch("core.config.ensure_ready", return_value={"app": {}}),
                    mock.patch("core.catalog.get_catalog", return_value=CATALOG),
                    mock.patch.multiple(
                        ap, _load_state=mock.Mock(return_value=saved), _save_state=mock.DEFAULT,
                        read_daily_count=mock.Mock(return_value=0), load_item_names_cache=mock.Mock(),
                        fetch_item_names=mock.Mock(return_value=(0, 0)),
                    ) as state_mocks,
                ):
                    service.run()

                self.assertEqual(post.call_args.args[0], loop[expected_position])
                saved = state_mocks["_save_state"].call_args.args[0]
                self.assertEqual(saved["rolimons_position"], expected_position + 1)
                self.assertEqual(saved["loop_signature"], json.dumps(loop, sort_keys=True))


class TestRobuxRule(unittest.TestCase):
    # CATALOG above: id "1" rap 100; id "2" rap 200 (details[2] is rap)
    COPIES = [{"asset_id": "1", "name": "Low", "is_on_hold": False},
              {"asset_id": "2", "name": "Mid", "is_on_hold": False}]

    def setUp(self):
        for p in (mock.patch("core.config.ensure_ready",
                             return_value={"app": {}}),
                  mock.patch.object(ap, "bump_daily_count",
                                    return_value=1),
                  mock.patch.object(ap, "send_to_discord",
                                    return_value=False)):
            p.start()
            self.addCleanup(p.stop)

    def _post_one(self, robux):
        svc = ap.AdPosterService()
        entry = {"kind": "custom", "offering": [1, 2],
                 "offer_robux": robux, "asking_ids": [], "asking_tags": []}
        with mock.patch("core.inventory.fetch_collectibles",
                         return_value=self.COPIES), \
             mock.patch.object(svc, "_cfg",
                               return_value={"trade_loop": [entry]}), \
             mock.patch.object(ap, "post_trade_ad",
                               return_value=(True, "posted")) as post:
            return svc._post_one(entry, {"exclude_hold": True}, 7,
                                 "roli", "cookie", CATALOG), post

    def test_robux_over_half_rap_skips_without_posting(self):
        # offered RAP = 100 + 200 = 300; 200 > 150 -> skip, no POST
        result, post = self._post_one(200)
        self.assertEqual(result, "skip")
        post.assert_not_called()

    def test_robux_within_half_rap_posts(self):
        result, post = self._post_one(150)
        self.assertEqual(result, "posted")
        post.assert_called_once()

    def test_unresolved_rap_without_robux_posts(self):
        # id 999 is owned but has no catalog entry -> no RAP basis, so the
        # rule is skipped (mirrors the UI) and the trade still posts
        svc = ap.AdPosterService()
        entry = {"kind": "custom", "offering": [999],
                 "offer_robux": 0, "asking_ids": [], "asking_tags": []}
        copies = [{"asset_id": "999", "name": "Mystery", "is_on_hold": False}]
        self.assertEqual(ap._offer_rap([999], CATALOG), None)
        with mock.patch("core.inventory.fetch_collectibles",
                         return_value=copies), \
             mock.patch.object(svc, "_cfg",
                               return_value={"trade_loop": [entry]}), \
             mock.patch.object(ap, "post_trade_ad",
                               return_value=(True, "posted")) as post:
            result = svc._post_one(entry, {"exclude_hold": True}, 7,
                                   "roli", "cookie", CATALOG)
        self.assertEqual(result, "posted")
        post.assert_called_once()


if __name__ == "__main__":
    unittest.main()
