import unittest

from services import trade_alerter as ta


LEGACY = 16413496
BUNDLE = 226843609127037
DETAILS = {
    str(LEGACY): ["zOMG Hat Selling!", "", 85912, -1, 0, 0, 0, 0, "", 2, BUNDLE],
    "1028606": ["Control Asset", "", 100, 100, 0, 0, 0, 0, "", 1, 1028606],
}


class AlertBundleIdTest(unittest.TestCase):
    def test_scraped_bundle_normalizes_to_canonical_id_and_keeps_source(self):
        entry = ta._item_entry(LEGACY, DETAILS)
        self.assertEqual(entry["id"], BUNDLE)
        self.assertEqual(entry["source_id"], LEGACY)
        self.assertEqual(entry["thumbnail_id"], BUNDLE)
        self.assertTrue(entry["is_bundle"])

    def test_canonical_inventory_and_wanted_ids_match_scraped_bundle(self):
        ad = [1, 1, 42, "Trader", {"items": []}, {"items": [LEGACY], "tags": []}]
        (trade,) = ta.process_trade_ads(
            [ad],
            DETAILS)
        self.assertTrue(ta.should_alert_trade(
            trade, {str(BUNDLE)}, set(), False, False))
        wanted_ad = [2, 1, 42, "Trader", {"items": [LEGACY]},
                     {"items": [1028606]}]
        (trade,) = ta.process_trade_ads([wanted_ad], DETAILS)
        self.assertTrue(ta.should_alert_trade(
            trade, set(), {str(BUNDLE)}, False, False))

    def test_assets_and_special_tags_keep_their_existing_ids(self):
        details = dict(DETAILS, **{
            "1028606": ["Asset", "", 100, 100, 0, 0, 0, 0, "", 1, 1028606]})
        asset = ta._item_entry(1028606, details)
        tag = ta._item_entry(3, details)
        self.assertEqual(asset["id"], 1028606)
        self.assertEqual(tag["id"], 3)
        self.assertTrue(tag["is_tag"])

    def test_asset_identity_never_uses_a_bundle_metadata_slot(self):
        details = {"1028606": ["Asset", "", 100, 100, 0, 0, 0, 0, "", 1, 999]}
        self.assertEqual(ta._item_entry(1028606, details)["id"], 1028606)

    def test_malformed_bundle_identity_is_rejected(self):
        details = {str(LEGACY): ["Bundle", "", 1, 1, 0, 0, 0, 0, "", 2, "bad"]}
        problems = []
        self.assertIsNone(ta._item_entry(LEGACY, details, problems))
        self.assertIn("bundle", problems[0]["reason"])

    def test_truncated_bundle_row_never_falls_back_to_legacy_identity(self):
        problems = []
        details = {str(LEGACY): DETAILS[str(LEGACY)][:10]}
        self.assertIsNone(ta._item_entry(LEGACY, details, problems))
        self.assertIn("bundle", problems[0]["reason"])

    def test_legacy_hold_fallback_compares_as_canonical_bundle(self):
        service = ta.TradeAlertsService()
        service._hold_cache_source["42"] = "rolimons"
        service._hold_known["42"] = {str(LEGACY)}
        trade = {"player_id": 42,
                 "offer_items": [ta._item_entry(LEGACY, DETAILS)],
                 "request_items": []}
        service._held_items = lambda player_id: {str(LEGACY)}
        self.assertTrue(service._hold_blocked(
            trade, {"hold_scope": "all", "wanted": set()}))


if __name__ == "__main__":
    unittest.main()
