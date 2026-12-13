import unittest
from unittest import mock

from core import catalog
import rolimons_api
from services import ad_poster


class Response:
    status_code = 200
    url = "https://www.rolimons.com/tradeadcreate"

    def __init__(self, text):
        self.text = text


class TradeAdBundleIdsTest(unittest.TestCase):
    def setUp(self):
        rolimons_api._reset_trade_ad_item_map()

    def test_maps_only_consistent_bundle_rows_and_caches_success(self):
        calls = []
        html = """<script>var item_details = {
          "1:123": ["Hat", "", 1, 1, 0, 1, 0, 0, 0, 1, 123, 123],
          "2:504989506044": ["Face", "", 1, 1, 0, 1, 0, 0, 0, 2, 504989506044, 162200666],
          "2:9": ["Wrong", "", 1, 1, 0, 1, 0, 0, 0, 1, 9, 88],
          "2:10": ["Mismatch", "", 1, 1, 0, 1, 0, 0, 0, 2, 11, 99],
          "2:12": ["Bad", "", 1, 1, 0, 1, 0, 0, 0, 2, 12, true]
        };</script>"""

        def fetch(url, **kwargs):
            calls.append((url, kwargs))
            return Response(html)

        expected = {"504989506044": "162200666"}
        self.assertEqual(rolimons_api.trade_ad_item_map(fetcher=fetch, now=100), expected)
        self.assertEqual(rolimons_api.trade_ad_item_map(fetcher=fetch, now=200), expected)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], rolimons_api.TRADE_AD_CREATE_URL)
        self.assertFalse(calls[0][1]["allow_redirects"])

    def test_conflicting_bundle_rows_reject_the_feed(self):
        html = """<script>var item_details = {
          "2:10": ["A", "", 1, 1, 0, 1, 0, 0, 0, 2, 10, 20],
          "2:10": ["B", "", 1, 1, 0, 1, 0, 0, 0, 2, 10, 21]
        };</script>"""
        with self.assertRaises(rolimons_api.TradeAdMapError):
            rolimons_api.parse_trade_ad_item_map(html)

    def test_post_boundary_changes_bundle_ids_only(self):
        trade = {
            "offering": [504989506044, 1028606],
            "asking_ids": [226843609127037, 123],
            "asking_tags": [3], "offer_robux": 0,
        }
        payload_trade = rolimons_api.trade_ad_payload_ids(
            trade, {"504989506044", "226843609127037"},
            {"504989506044": "162200666", "226843609127037": "16413496"})
        self.assertEqual(payload_trade["offering"], [162200666, 1028606])
        self.assertEqual(payload_trade["asking_ids"], [16413496, 123])
        self.assertEqual(trade["offering"], [504989506044, 1028606])
        self.assertEqual(trade["asking_ids"], [226843609127037, 123])
        self.assertEqual(payload_trade["asking_tags"], [3])

    def test_unmapped_bundle_raises_without_mutating_trade(self):
        trade = {"offering": [504989506044], "asking_ids": [1]}
        with self.assertRaises(rolimons_api.UnmappedTradeAdBundle) as caught:
            rolimons_api.trade_ad_payload_ids(trade, {"504989506044"}, {})
        self.assertEqual(caught.exception.bundle_id, "504989506044")
        self.assertEqual(trade["offering"], [504989506044])

    def test_poster_posts_legacy_ids_but_notifies_with_canonical_ids(self):
        bundle_id, legacy_id = 504989506044, 162200666
        entry = {"kind": "custom", "offering": [bundle_id], "offer_robux": 0,
                 "asking_ids": [bundle_id], "asking_tags": []}
        service = ad_poster.AdPosterService()
        posted, notified = [], []
        catalog_data = {str(bundle_id): ["Orange Starface", "OSF", 2848, 0]}
        with mock.patch("core.inventory.fetch_collectibles", return_value=[
                {"asset_id": str(bundle_id), "is_on_hold": False}]), \
             mock.patch.object(service, "_cfg", return_value={"trade_loop": [entry]}), \
             mock.patch.dict(catalog._CACHE, {"bundles": {str(bundle_id)}}), \
             mock.patch.object(rolimons_api, "trade_ad_item_map",
                               return_value={str(bundle_id): str(legacy_id)}), \
             mock.patch.object(ad_poster, "post_trade_ad",
                               side_effect=lambda trade, *_: posted.append(trade) or (True, "ok")), \
             mock.patch.object(ad_poster, "send_to_discord",
                               side_effect=lambda *args, **kwargs:
                               notified.append(args[1]) or True), \
             mock.patch("core.config.ensure_ready", return_value={"app": {}}):
            result = service._post_one(entry, {"exclude_hold": True}, 7,
                                       "roli", "cookie", catalog_data)
        self.assertEqual(result, "posted")
        self.assertEqual(posted[0]["offering"], [legacy_id])
        self.assertEqual(posted[0]["asking_ids"], [legacy_id])
        self.assertEqual(notified[0]["offering"], [bundle_id])
        self.assertEqual(notified[0]["asking_ids"], [bundle_id])

    def test_poster_skips_unmapped_bundle_without_posting(self):
        bundle_id = 504989506044
        entry = {"kind": "custom", "offering": [bundle_id], "offer_robux": 0,
                 "asking_ids": [], "asking_tags": []}
        service = ad_poster.AdPosterService()
        logs = []
        service.log = logs.append
        with mock.patch("core.inventory.fetch_collectibles", return_value=[
                {"asset_id": str(bundle_id), "is_on_hold": False}]), \
             mock.patch.object(service, "_cfg", return_value={"trade_loop": [entry]}), \
             mock.patch.dict(catalog._CACHE, {"bundles": {str(bundle_id)}}), \
             mock.patch.object(rolimons_api, "trade_ad_item_map", return_value={}), \
             mock.patch.object(ad_poster, "post_trade_ad") as post:
            result = service._post_one(entry, {"exclude_hold": True}, 7,
                                       "roli", "cookie",
                                       {str(bundle_id): ["Orange Starface", "", 2848, 0]})
        self.assertEqual(result, "skip")
        post.assert_not_called()
        self.assertIn("not listed", " ".join(logs).lower())

    def test_explicit_bundle_ids_do_not_alias_unmapped_bundle_names(self):
        itemdetails = {
            "1": ["Asset", "A", 1, 1],
            "504989506044": ["Bundle", "", 1, 1],
        }
        rows = catalog.search_catalog(
            "face", itemdetails, routility_aliases={"504989506044": ["face"]},
            bundle_ids={"504989506044"})
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
