import unittest
from unittest import mock

from adurite_api import _cv2_deal, fetch_valued_items, find_deals
from core import catalog


BUNDLE_ID = "246995774989589"
LISTING = {
    "limited_id": int(BUNDLE_ID), "limited_type": "Bundle",
    "limited_name": "Torque the Blue Orc", "numeric_price": 10,
    "seller_name": "fixture", "card": True, "rap": 5000,
}


class AduriteBundleIdsTest(unittest.TestCase):
    def setUp(self):
        catalog._CACHE.update(at=0.0, data=None, bundles=None)

    def test_valuation_and_deal_keep_catalog_bundle_kind(self):
        data = {
            "assets": {},
            "bundles": {BUNDLE_ID: ["Torque the Blue Orc", "", 5000, 6000]},
        }
        with mock.patch.object(catalog, "get_catalog", return_value={
                **data["assets"], **data["bundles"]}), \
             mock.patch.object(catalog, "bundle_ids", return_value={BUNDLE_ID}):
            valued = fetch_valued_items(
                snipe_mode=True, snipe_ids=[BUNDLE_ID])
        self.assertTrue(valued[BUNDLE_ID]["is_bundle"])
        (deal,) = find_deals([LISTING], valued, 10000, {"card": True})
        self.assertTrue(deal["is_bundle"])
        self.assertEqual(deal["item_id"], BUNDLE_ID)

    def test_bundle_deal_uses_bundle_thumbnail_and_roblox_link(self):
        deal = {
            "item_id": BUNDLE_ID, "is_bundle": True,
            "name": LISTING["limited_name"], "alias": "", "seller": "fixture",
            "value": 6000, "rap": 5000, "price": 10, "rate": 1666.7,
            "payment_labels": ["Card"], "sniped": True,
        }
        calls = []

        def thumbnails(ids, bundle_ids=()):
            calls.append((ids, bundle_ids))
            return {BUNDLE_ID: "https://img.test/bundle.png"}

        with mock.patch("core.thumbs.fetch_thumbnails", side_effect=thumbnails):
            payload = _cv2_deal(deal)
        content = payload["components"][0]["components"][0]["components"][0]["content"]
        self.assertIn(f"https://www.roblox.com/bundles/{BUNDLE_ID}", content)
        self.assertEqual(calls, [([BUNDLE_ID], {BUNDLE_ID})])
        buttons = payload["components"][0]["components"][-1]["components"]
        self.assertEqual(buttons[0]["url"], "https://adurite.com/")
        with mock.patch("core.thumbs.fetch_thumbnails", side_effect=thumbnails):
            helper = _cv2_deal(deal, helper_links=True)
        url = helper["components"][0]["components"][-1]["components"][0]["url"]
        self.assertIn(f"#limdex=1&id={BUNDLE_ID}&kind=bundle&cents=1000&", url)


if __name__ == "__main__":
    unittest.main()
