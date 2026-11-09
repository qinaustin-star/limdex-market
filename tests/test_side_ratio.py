"""Same-side ratio cap (_side_ratio_ok) semantics.

Each side is judged against the items ON THAT SIDE:
- buying:  their whole offered side vs N% of the watched items in it
- selling: their whole requested side vs N% of my OWNED items in it
A mixed ad gets both checks; failing either filters the trade.
Source of truth: real-trade regression (cvihp ad 2026-11-01) - ad offered
150k, requested my 85k hair + 2 unowned items; user expects a reject.
"""
import unittest

from services import trade_alerter as ta


def _item(item_id, value, tag=False):
    return {"name": f"item{item_id}", "value": value, "rap": value,
            "id": item_id, "is_tag": tag, "is_projected": False}


def _trade(offer_items, request_items):
    return {"id": 7, "player_id": 42, "player_name": "Trader",
            "offer_items": offer_items, "request_items": request_items,
            "offer_value": sum(i["value"] for i in offer_items
                               if not i["is_tag"]),
            "request_value": sum(i["value"] for i in request_items
                                 if not i["is_tag"])}


INVENTORY = {"100", "101"}   # my items
WANTED = {"900", "901"}      # items I watch


class TestTradingSide(unittest.TestCase):
    """They want my items: their whole request side can't exceed N% of my
    owned items inside that request."""

    def test_pure_request_passes(self):
        # they offer 100, want only my 100 exactly
        trade = _trade([_item(5000, 100)], [_item(100, 100)])
        self.assertTrue(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))

    def test_pure_request_of_all_my_items_passes(self):
        # every requested item is mine: request == anchor, no filler
        trade = _trade([_item(5000, 220)],
                       [_item(100, 100), _item(101, 60)])
        self.assertTrue(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))

    def test_unowned_requests_beyond_ratio_are_rejected(self):
        # my 100 anchor plus 300 of junk I don't own -> 400 > 150% x 100
        trade = _trade([_item(5000, 100)],
                       [_item(100, 100), _item(7000, 300)])
        self.assertFalse(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))

    def test_a_mix_of_mine_and_theirs_beyond_ratio_is_rejected(self):
        # anchor 100+60=150 -> cap 225; with 100 of unowned filler totals 260
        trade = _trade([_item(5000, 100)],
                       [_item(100, 100), _item(101, 60), _item(7000, 100)])
        self.assertFalse(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))

    def test_denominator_counts_only_owned_requests(self):
        # the 300 item they want is NOT mine: numerator, not denominator
        trade = _trade([_item(5000, 100)],
                       [_item(100, 100), _item(7000, 300)])
        self.assertFalse(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))

    def test_multiple_owned_requests_pool_their_values(self):
        # owned requests 100+50=150 -> cap 225; request total 220 passes
        trade = _trade([_item(5000, 200)],
                       [_item(100, 100), _item(101, 50), _item(7000, 70)])
        self.assertTrue(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))

    def test_regression_cvihp_downgrade_ad(self):
        # real ad that slipped through: offered 150k, requested my 85k
        # hair + 2 unowned items (151k) -> 151k > 150% x 85k, must reject
        trade = _trade([_item(2000, 150000)],
                       [_item(71427264, 85000), _item(8000, 40000),
                        _item(8001, 26000)])
        self.assertFalse(ta._side_ratio_ok(trade, {"71427264"},
                                           set(), 150))


class TestWantedSide(unittest.TestCase):
    """They offer watched items: their whole offered side can't exceed N%
    of the watched items inside it."""

    def test_pure_match_passes(self):
        # watched 100, filler 20 -> offer 120 <= 150
        trade = _trade([_item(900, 100), _item(5000, 20)], [])
        self.assertTrue(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))

    def test_filler_beyond_ratio_is_rejected(self):
        # watched 100, filler 80 -> offer 180 > 150
        trade = _trade([_item(900, 100), _item(5000, 80)], [])
        self.assertFalse(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))

    def test_multiple_watched_items_pool_their_values(self):
        # watched 100+80=180 -> cap 270; their side 270 stays within it
        trade = _trade([_item(900, 100), _item(901, 80), _item(5000, 90)], [])
        self.assertTrue(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))

    def test_tags_count_on_neither_side(self):
        trade = _trade([_item(900, 100), _item(5000, 40)],
                       [_item(1, 0, tag=True)])
        self.assertTrue(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))


class TestMixedAd(unittest.TestCase):
    def test_passing_both_sides_alerts(self):
        trade = _trade([_item(900, 100), _item(5000, 20)], [_item(100, 100)])
        self.assertTrue(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))

    def test_failing_either_side_filters(self):
        # selling side over (request 300 vs cap 150), buying side within
        trade = _trade([_item(900, 100)],
                       [_item(100, 100), _item(7000, 200)])
        self.assertFalse(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))
        # buying side over (offer 180 > cap 150), selling side within
        trade = _trade([_item(900, 100), _item(5000, 80)],
                       [_item(100, 100)])
        self.assertFalse(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))

    def test_zero_ratio_disables_the_check(self):
        trade = _trade([_item(900, 100), _item(5000, 9000)],
                       [_item(100, 100)])
        self.assertTrue(ta._side_ratio_ok(trade, INVENTORY, WANTED, 0))

    def test_no_matched_items_means_no_check(self):
        trade = _trade([_item(5000, 9000)], [_item(7000, 9000)])
        self.assertTrue(ta._side_ratio_ok(trade, INVENTORY, WANTED, 150))


if __name__ == "__main__":
    unittest.main()
