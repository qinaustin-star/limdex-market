import unittest
from unittest import mock

from core import catalog, routility_ads
import rolimons_api
from services import ad_poster


CROWN = 10159600649
FACE = 158380697314856
OLD_FACE = 494291269


class TradeAdBundleIdsTest(unittest.TestCase):
    def test_saved_ad_posts_exact_v2_example_without_changing_the_loop(self):
        from core import poster_loops
        saved = {"trades": [{"kind": "custom", "offering": [CROWN, CROWN],
                             "offer_robux": 100, "asking_ids": [FACE], "asking_tags": [0]}]}
        original = poster_loops.signature(saved)
        entry = poster_loops.read_saved_loops(saved)["rolimons"][0]
        service = ad_poster.AdPosterService()
        catalog_data = {str(CROWN): ["Crown", "", 1000, 0], str(FACE): ["Face", "", 7000, 0]}
        copies = [{"asset_id": str(CROWN), "is_on_hold": False, "is_bundle": False}] * 2
        with mock.patch("core.inventory.fetch_collectibles", return_value=copies), \
             mock.patch.object(service, "_cfg", return_value={"trade_loop": [entry]}), \
             mock.patch.dict(catalog._CACHE, {"bundles": {str(FACE)}}), \
             mock.patch("curl_cffi.requests.get", side_effect=AssertionError("unexpected fetch")), \
             mock.patch("requests.Session.post") as post, \
             mock.patch.object(service, "_notify_post") as notify, \
             mock.patch.object(ad_poster, "bump_daily_count", return_value=1) as count:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"success": True}
            result = service._post_one(entry, {}, 262672, "synthetic", "cookie", catalog_data)
        self.assertEqual(result, "posted")
        post.assert_called_once_with(
            "https://api.rolimons.com/tradeads/v2/createad",
            headers={"Cookie": "_RoliVerification=synthetic"}, timeout=15,
            allow_redirects=False, json={
                "player_id": 262672,
                "offer": {"items": [{"item_id": CROWN, "item_type": 1},
                                    {"item_id": CROWN, "item_type": 1}], "robux": 100},
                "request": {"items": [{"item_id": FACE, "item_type": 2}], "tags": ["upgrade"]}})
        count.assert_called_once_with()
        self.assertEqual(notify.call_args.args[0]["asking_ids"], [FACE])
        self.assertEqual(notify.call_args.kwargs["bundle_ids"], {str(FACE)})
        self.assertEqual(poster_loops.signature(saved), original)

    def test_mixed_items_and_string_tags_in_both_sides_preserve_order(self):
        trade = {"offering": [FACE, CROWN, FACE], "asking_ids": [CROWN, FACE],
                 "asking_tags": rolimons_api.parse_tags("Rare Items, PROJECTED")}
        payload = rolimons_api.trade_ad_payload(trade, "7", {str(FACE)})
        face, crown = {"item_id": FACE, "item_type": 2}, {"item_id": CROWN, "item_type": 1}
        self.assertEqual(payload, {
            "player_id": 7, "offer": {"items": [face, crown, face]},
            "request": {"items": [crown, face], "tags": ["rares", "projecteds"]}})

    def _post_face(self, copies, bundles=(), requested=()):
        service = ad_poster.AdPosterService()
        entry = {"kind": "custom", "offering": [FACE], "asking_ids": list(requested),
                 "asking_tags": [0]}
        with mock.patch("core.inventory.fetch_collectibles", return_value=copies), \
             mock.patch.object(service, "_cfg", return_value={"trade_loop": [entry]}), \
             mock.patch.dict(catalog._CACHE, {"bundles": set(bundles)}), \
             mock.patch("requests.Session.post") as post, \
             mock.patch.object(service, "_notify_post"), \
             mock.patch.object(ad_poster, "bump_daily_count", return_value=1):
            post.return_value.status_code = 201
            post.return_value.json.return_value = {"success": True}
            result = service._post_one(entry, {}, 7, "synthetic", "cookie", {})
        return result, post

    def test_inventory_bundle_type_works_before_catalog_refresh(self):
        row = {"asset_id": str(FACE), "is_on_hold": False, "is_bundle": True}
        result, post = self._post_face([row])
        self.assertEqual(result, "posted")
        self.assertEqual(post.call_args.kwargs["json"]["offer"],
                         {"items": [{"item_id": FACE, "item_type": 2}]})

    def test_public_inventory_does_not_guess_unlisted_asset_type(self):
        result, post = self._post_face([{"asset_id": str(FACE), "is_on_hold": False}])
        self.assertEqual(result, "skip")
        post.assert_not_called()

    def test_ambiguous_or_unresolved_ids_never_post_as_assets(self):
        row = {"asset_id": str(FACE), "is_on_hold": False, "is_bundle": False}
        result, post = self._post_face([row], [str(FACE)])
        self.assertEqual(result, "skip")
        post.assert_not_called()
        result, post = self._post_face([dict(row, is_bundle=True)], [str(FACE)], [OLD_FACE])
        self.assertEqual(result, "skip")
        post.assert_not_called()

    def test_malformed_ids_tags_amounts_and_cookie_never_leave_the_process(self):
        trade = {"offering": [CROWN], "asking_ids": [], "asking_tags": [0]}
        with mock.patch("requests.Session.post") as post:
            for change in ({"offering": [False]}, {"offering": [0]}, {"asking_ids": [-1]},
                           {"offering": [CROWN] * 5}, {"offering": []}, {"asking_tags": []},
                           {"asking_tags": [True]}, {"asking_tags": [99]}, {"offer_robux": -5}):
                with self.subTest(change=change):
                    self.assertFalse(rolimons_api.post_trade_ad(
                        dict(trade, **change), 7, "synthetic", set())[0])
            for token in ("", "a; other=1", "a\r\nOther: injected"):
                self.assertFalse(rolimons_api.post_trade_ad(trade, 7, token, set())[0])
            post.assert_not_called()

    def test_no_retry_or_secret_leak_on_unconfirmed_post(self):
        trade = {"offering": [CROWN], "asking_ids": [], "asking_tags": [0]}
        for status, result in ((200, {"success": "false"}), (200, []), (403, {}), (307, {}), (429, {})):
            with self.subTest(status=status), mock.patch("requests.Session.post") as post:
                post.return_value.status_code = status
                post.return_value.json.return_value = result
                post.return_value.text = "synthetic-secret"
                ok, msg = rolimons_api.post_trade_ad(trade, 7, "synthetic-secret", set())
                self.assertFalse(ok)
                self.assertNotIn("synthetic-secret", msg)
                post.assert_called_once()
        with mock.patch("requests.Session.post", side_effect=TimeoutError("synthetic-secret")) as post:
            ok, msg = rolimons_api.post_trade_ad(trade, 7, "synthetic-secret", set())
            self.assertFalse(ok)
            self.assertNotIn("synthetic-secret", msg)
            post.assert_called_once()

    def test_routility_resolves_inventory_bundle_before_catalog_refresh(self):
        service = ad_poster.AdPosterService()
        entry = {"kind": "custom", "offering": [FACE], "asking_tags": [0]}
        cfg = {"_provider": "routility", "_session": {}}
        copies = [{"asset_id": str(FACE), "is_on_hold": False, "is_bundle": True}]
        with mock.patch("core.inventory.fetch_collectibles", return_value=copies), \
             mock.patch.object(service, "_cfg", return_value={"trade_loop": [entry]}), \
             mock.patch.object(service, "_notify_post") as notify, \
             mock.patch.object(ad_poster, "bump_daily_count"), \
             mock.patch.object(ad_poster, "post_trade_ad") as rolimons, \
             mock.patch.object(routility_ads, "bundle_item_ids", return_value={}) as mapping, \
             mock.patch.object(routility_ads, "post_ad", return_value=("posted", "", 0)) as post:
            def attempt(details):
                return service._post_one(entry, cfg, 7, "", "synthetic", details)

            self.assertEqual(attempt(catalog.ItemCatalog({}, {})), "skip")
            mapping.return_value = {str(FACE): str(OLD_FACE)}
            self.assertEqual(attempt(catalog.ItemCatalog({str(FACE): ["Asset"]}, {})), "skip")
            post.assert_not_called()
            self.assertEqual(attempt(catalog.ItemCatalog({}, {})), "posted")
            post.assert_called_once()
            self.assertEqual(post.call_args.args[0]["offering"], [OLD_FACE])
            self.assertEqual(notify.call_args.args[0]["offering"], [FACE])
            self.assertEqual(entry["offering"], [FACE])
            rolimons.assert_not_called()

    def test_routility_post_boundary_changes_bundle_ids_only(self):
        trade = {
            "offering": [504989506044, 1028606],
            "asking_ids": [226843609127037, 123],
            "asking_tags": [3], "offer_robux": 0,
        }
        payload_trade = routility_ads.trade_ad_payload_ids(
            trade, {"504989506044", "226843609127037"},
            {"504989506044": "162200666", "226843609127037": "16413496"})
        self.assertEqual(payload_trade["offering"], [162200666, 1028606])
        self.assertEqual(payload_trade["asking_ids"], [16413496, 123])
        self.assertEqual(trade["offering"], [504989506044, 1028606])
        self.assertEqual(trade["asking_ids"], [226843609127037, 123])
        self.assertEqual(payload_trade["asking_tags"], [3])

    def test_unmapped_bundle_raises_without_mutating_trade(self):
        trade = {"offering": [504989506044], "asking_ids": [1]}
        with self.assertRaises(routility_ads.UnmappedTradeAdBundle) as caught:
            routility_ads.trade_ad_payload_ids(trade, {"504989506044"}, {})
        self.assertEqual(caught.exception.bundle_id, "504989506044")
        self.assertEqual(trade["offering"], [504989506044])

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
