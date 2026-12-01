"""Offline contracts against public raw source rows; never read app configuration."""
import copy
import json
from pathlib import Path
import unittest
from unittest import mock

from core import catalog, filter_export, inventory, thumbs
from services import trade_alerter

SAMPLES = json.loads((Path(__file__).parent / "fixtures" / "rolimons_schema_samples.json").read_text(encoding="utf-8"))


class RolimonsSchemaContracts(unittest.TestCase):
    def setUp(self):
        self.raw = copy.deepcopy(SAMPLES)
        self.api = {**self.raw["api_v3"]["assets"], **self.raw["api_v3"]["bundles"]}
        # A network attempt is a test bug, not an integration requirement.
        patcher = mock.patch("requests.sessions.Session.request", side_effect=AssertionError("offline contract"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_api_value_rap_demand_trend_projected_and_acronym(self):
        row = catalog.catalog_entry(1029025, self.api)
        self.assertEqual((row["value"], row["rap"], row["demand"], row["trend"], row["projected"]),
                         (450000, 422840, 4, 2, False))
        self.assertEqual(catalog.search_catalog("CF", self.api)[0]["id"], "1029025")
        row = catalog.catalog_entry("139578207", self.api)
        self.assertEqual((row["value"], row["rap"], row["projected"]), (-1, 38374, True))

    def test_api_rare_is_index_eight_for_assets_and_bundles(self):
        for item_id in ("1031429", "28384435221791"):
            with self.subTest(item_id=item_id):
                self.assertTrue(catalog.catalog_entry(item_id, self.api)["rare"])
                self.assertTrue(catalog.search_catalog(item_id, self.api)[0]["rare"])

    def test_trade_page_projected_is_five_not_api_seven(self):
        for item_id, expected in ((139578207, True), (1031429, False), (1029025, False)):
            with self.subTest(item_id=item_id):
                row = trade_alerter._item_entry(item_id, self.raw["trade_page"])
                self.assertIs(row["is_projected"], expected)
        row = trade_alerter._item_entry("139578207", self.raw["trade_page"])
        self.assertEqual((row["value"], row["rap"]), (38374, 38374))
        self.assertIsNone(trade_alerter._item_entry("missing", self.raw["trade_page"]))

    def test_supported_null_and_minus_one_are_source_specific(self):
        page = self.raw["trade_page"]["1029025"]
        self.assertIsNone(page[5])
        self.assertEqual(self.api["1029025"][7], -1)
        for flag in (None, 0, -1):
            with self.subTest(flag=flag):
                page[5] = flag
                self.assertFalse(trade_alerter._item_entry("1029025", self.raw["trade_page"])["is_projected"])
        for flag in ("false", "1", True):
            page[5] = flag
            self.assertIsNone(trade_alerter._item_entry("1029025", self.raw["trade_page"]))
        self.assertIsNone(catalog.catalog_entry("missing", self.api))
        self.assertIsNone(catalog.catalog_entry("short", {"short": ["short"]}))

    def test_trade_bundle_alias_is_not_the_bundle_target_id(self):
        row = self.raw["trade_page"]["16413496"]
        self.assertEqual((row[9], row[10]), (2, 226843609127037))
        self.assertNotEqual("16413496", str(row[10]))

    def test_missing_projected_classification_cannot_pass_projected_guard(self):
        self.raw["trade_page"]["139578207"] = self.raw["trade_page"]["139578207"][:5]
        # Synthetic ad envelope; all actual item fields come from public rows.
        ad = [1, 0, 0, "offline", {"items": [139578207]}, {"items": [1029025]}]
        stats = {}
        trades = trade_alerter.process_trade_ads([ad], self.raw["trade_page"], stats)
        self.assertFalse(any(trade_alerter.should_alert_trade(trade, set(), set(), False, True) for trade in trades))
        self.assertEqual(stats['incomplete'], 1)

    def test_malformed_numeric_metadata_is_unknown_not_money(self):
        for index in (2, 3):
            for value in (True, '100', float('nan'), float('inf'), 10 ** 1000):
                row = copy.deepcopy(self.raw['trade_page']['139578207']); row[index] = value
                with self.subTest(index=index, value=str(value)[:20]):
                    self.assertIsNone(trade_alerter._item_entry('139578207', {'139578207': row}))

    def test_catalog_parser_preserves_namespace_and_source_fields(self):
        blob = self.raw["catalog_page"]
        parsed = filter_export.parse_item_details("<script>var item_details=" + json.dumps(blob, separators=(",", ":")) + ";</script>")
        self.assertEqual(parsed, blob)
        ids, _ = filter_export.evaluate_filters({"rcf_native_btn_filter-button-bundle-types-dynamic-head": "true"}, blob)
        self.assertEqual(ids, [939596])
        ids, _ = filter_export.evaluate_filters({"rcf_native_btn_filter-button-category-only-projecteds": "true"}, blob)
        self.assertEqual(ids, [139578207])
        ids, _ = filter_export.evaluate_filters({"rcf_native_btn_filter-button-category-only-rares": "true"}, blob)
        self.assertEqual(ids, [1031429])

    def test_catalog_premium_copies_are_thirteen_not_deleted_twelve(self):
        blob = {"1:139578207": self.raw["catalog_page"]["1:139578207"]}
        ids, _ = filter_export.evaluate_filters({"rcf_native_txt_filter-premium-copies-min": "248", "rcf_native_txt_filter-premium-copies-max": "248"}, blob)
        self.assertEqual(ids, [139578207])

    def test_catalog_available_copies_remain_total_minus_deleted(self):
        blob = {"1:139578207": self.raw["catalog_page"]["1:139578207"]}
        ids, _ = filter_export.evaluate_filters({"rcf_native_txt_filter-available-copies-min": "1689", "rcf_native_txt_filter-available-copies-max": "1689"}, blob)
        self.assertEqual(ids, [139578207])

    def test_inventory_enrichment_and_completed_thumbnail_shape(self):
        images = thumbs._parse_thumbs(self.raw["asset_thumbnails"])
        images.update(thumbs._parse_thumbs(self.raw["bundle_thumbnails"]))
        copies = [{"asset_id": "139578207", "name": "", "is_on_hold": held} for held in (False, True)]
        row = inventory.enrich_inventory(copies, self.api, images)[0]
        self.assertEqual((row["id"], row["copies"], row["held"], row["value"], row["rap"], row["projected"]),
                         ("139578207", 2, 1, -1, 38374, True))
        self.assertEqual(row["image_url"], images["139578207"])
        self.assertIn("939596", images)
        self.assertEqual(thumbs._parse_thumbs({"data": [{"targetId": 1, "state": "Pending", "imageUrl": "ignored"}]}), {})

    def test_collectibles_documented_id_name_and_boolean_hold_boundary(self):
        # Synthetic envelope follows inventory.roblox.com/docs/json/v1;
        # no public or private player's inventory is captured in fixtures.
        response = mock.Mock(status_code=200)
        response.json.return_value = {"data": [{"assetId": 139578207, "name": "Tri-Laser 333", "isOnHold": False}], "nextPageCursor": None}
        fetcher = mock.Mock(return_value=response)
        rows = inventory.fetch_collectibles(123, fetcher=fetcher, require_hold=True)
        self.assertEqual(rows, [{"asset_id": "139578207", "name": "Tri-Laser 333", "is_on_hold": False}])
        response.json.return_value["data"][0]["isOnHold"] = "false"
        with self.assertRaises(inventory.InventoryError):
            inventory.fetch_collectibles(123, fetcher=fetcher, require_hold=True)


if __name__ == "__main__":
    unittest.main()
