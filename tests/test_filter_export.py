"""Server-side re-run of the extension's export filters (core/filter_export.py
+ POST /api/export/run)."""
import json
import shutil
import tempfile
import unittest
from unittest import mock

from core import filter_export as fx
from core import config as core_config
from core import state
from webui import server as srv

HTML = ('<script>var item_details = {"1:1028606":["Red Baseball Cap","asset:8",0,'
        '1180509925,1479513600,1397,49914,63,1303,72362,3042,118963,45228,3320,2134,'
        'null,null,null,null,null,null,null,1303,"thumb",1,1028606],'
        '"2:939596":["The Jade Catseye","bundle:4",14999,1729036397,1750111118,'
        '14299,2747,31,18362,null,null,null,null,null,null,null,null,null,null,'
        'null,null,null,18362,"thumb",2,939596],'
        '"1:1031429":["Domino Crown","asset:8",0,1181079350,1479513600,'
        '68686868686,61843,1,5726071,7,6,25,18,6,0,"DC",24000000,0,2,null,null,1,'
        '24000000,"thumb",1,1031429],'
        '"1:1029025":["Classic Fedora","asset:8",0,1,2,398000,121320,33,386709,'
        '3947,940,10646,6656,956,78,"CF",430000,4,2,null,null,null,430000,'
        '"thumb",1,1029025]};</script>')

BLOB = fx.parse_item_details(HTML)


class TestParse(unittest.TestCase):
    def test_rows_and_lengths(self):
        self.assertEqual(len(BLOB), 4)
        self.assertEqual({len(v) for v in BLOB.values()}, {26})

    def test_missing_blob_raises(self):
        with self.assertRaises(ValueError):
            fx.parse_item_details("<p>no blob here</p>")

    def test_escaped_quote_in_name(self):
        html = ('<script>var item_details = {"1:5":["Weird \\"Quote\\" Hat",'
                '"asset:8",0,1,2,100,1,1,100,1,1,10,5,0,0,"WQ",100,"thumb",1,5]};'
                '</script>')
        blob = fx.parse_item_details(html)
        self.assertEqual(blob["1:5"][0], 'Weird "Quote" Hat')


class TestEvaluate(unittest.TestCase):
    def test_empty_snapshot_returns_everything(self):
        ids, skipped = fx.evaluate_filters({}, BLOB)
        self.assertEqual(ids, [1028606, 939596, 1031429, 1029025])
        self.assertEqual(skipped, [])

    def test_native_value_range_uses_default_value(self):
        ids, _ = fx.evaluate_filters(
            {"rcf_native_txt_filter-value-min": "1000000"}, BLOB)
        self.assertEqual(ids, [1031429])

    def test_native_rap_range(self):
        ids, _ = fx.evaluate_filters(
            {"rcf_native_txt_filter-rap-min": "100000"}, BLOB)
        self.assertEqual(set(ids), {1031429, 1029025})

    def test_inactive_ranges_never_hide_null_fields(self):
        ids, _ = fx.evaluate_filters({}, BLOB)
        self.assertIn(939596, ids)  # bundle rows null out copies/value

    def test_active_copies_range_hides_bundles(self):
        ids, _ = fx.evaluate_filters({"rcf_custom_copies_min": "10"}, BLOB)
        self.assertNotIn(939596, ids)

    def test_hoarded_percent(self):
        ids, _ = fx.evaluate_filters({"rcf_custom_hoarded_min": "2", "rcf_custom_hoarded_max": "3"}, BLOB)
        self.assertEqual(ids, [1028606])

    def test_sellers_and_owners(self):
        ids, _ = fx.evaluate_filters({"rcf_custom_sellers_max": "40"}, BLOB)
        self.assertEqual(set(ids), {939596, 1031429, 1029025})
        ids, _ = fx.evaluate_filters(
            {"rcf_custom_owners_min": "1000", "rcf_custom_owners_max": "5000"},
            BLOB)
        self.assertEqual(ids, [1029025])

    def test_upmark_percent(self):
        ids, _ = fx.evaluate_filters(
            {"rcf_premium_min": "0", "rcf_premium_max": "10"}, BLOB)
        self.assertEqual(ids, [1028606])

    def test_demand_buttons(self):
        ids, _ = fx.evaluate_filters(
            {"rcf_native_btn_filter-button-demand-amazing": "true"}, BLOB)
        self.assertEqual(ids, [1029025])
        ids, _ = fx.evaluate_filters(
            {"rcf_native_btn_filter-button-demand-unassigned": "true"}, BLOB)
        self.assertEqual(set(ids), {1028606, 939596})

    def test_trend_button(self):
        ids, _ = fx.evaluate_filters(
            {"rcf_native_btn_filter-button-trend-stable": "true"}, BLOB)
        self.assertEqual(set(ids), {1031429, 1029025})

    def test_rares_only(self):
        ids, _ = fx.evaluate_filters(
            {"rcf_native_btn_filter-button-category-only-rares": "true"}, BLOB)
        self.assertEqual(ids, [1031429])

    def test_type_gate_from_subtype_buttons(self):
        ids, _ = fx.evaluate_filters(
            {"rcf_native_btn_filter-button-bundle-types-shoes": "true"}, BLOB)
        self.assertEqual(ids, [939596])
        _, skipped = fx.build_filter(
            {"rcf_native_btn_filter-button-bundle-types-shoes": "true"})
        self.assertIn("filter-button-bundle-types-shoes", skipped)

    def test_deleted_items(self):
        ids, _ = fx.evaluate_filters(
            {"rcf_deleted_items": '["1:1028606","2:939596"]'}, BLOB)
        self.assertEqual(set(ids), {1031429, 1029025})

    def test_drop_toggles_corrupt_json(self):
        ids, _ = fx.evaluate_filters(
            {"rcf_drop_enabled": "true", "rcf_drop_cfg": "not json",
             "rcf_deleted_items": "not json"}, BLOB)
        self.assertEqual(len(ids), 4)

    def test_available_and_premium_copies(self):
        ids, _ = fx.evaluate_filters(
            {"rcf_native_txt_filter-available-copies-min": "100",
             "rcf_native_txt_filter-available-copies-max": "100000"}, BLOB)
        self.assertEqual(set(ids), {1028606, 1029025})
        ids, _ = fx.evaluate_filters(
            {"rcf_native_txt_filter-premium-copies-max": "20"}, BLOB)
        self.assertEqual(ids, [1031429])

    def _drop(self, **kw):
        cfg = {"max_value_threshold": 100000,
               "price_ranges": [{"low": 0, "high": 20000, "tol": 200}],
               "whitelist": [], "tiers": [5000, 1000]}
        cfg.update(kw)
        return {"rcf_drop_enabled": "true", "rcf_drop_cfg": json.dumps(cfg)}

    def test_drop_hides_collapsed_item(self):
        html = ('<script>var item_details = {"1:888":["Collapsed","asset:8",0,1,2,'
                '900,1,3,100,1,1,10,5,0,0,"CO",3500,0,0,null,null,null,3500,'
                '"thumb",1,888]};</script>')
        blob = fx.parse_item_details(html)
        ids, _ = fx.evaluate_filters(self._drop(), blob)
        self.assertEqual(ids, [])
        ids, _ = fx.evaluate_filters(
            self._drop(whitelist=[888]), blob)
        self.assertEqual(ids, [888])

    def test_fixed_tiers_ignore_staged_one_offs_and_keep_empty_steps(self):
        self.assertEqual(len(fx.DEFAULT_VALUE_TIERS), 41)
        item = list(BLOB["1:1028606"])
        cfg = {"tiers": [1000, 25000, 38000], "price_ranges": [{"low": 0, "high": 100000, "tol": 200}]}
        for value, price, dropped in ((3000, 1000, False), (26000, 24500, False),
                                      (42000, 39000, True), (100000, 94000, True),
                                      (100001, 100, False)):
            with self.subTest(value=value):
                item[fx.VALUE] = value
                item[fx.RAP] = item[fx.BP] = price
                self.assertEqual(fx._is_drop_candidate(item, cfg), dropped)
                self.assertFalse(fx._is_drop_candidate(item, dict(cfg, whitelist=["1028606"])))

    def test_drop_projected_is_bp_only(self):
        html = ('<script>var item_details = {"1:777":["Proj","asset:8",0,1,2,'
                '900,1,1,5000,1,1,10,5,0,0,"PI",3500,0,0,1,null,null,3500,'
                '"thumb",1,777]};</script>')
        blob = fx.parse_item_details(html)
        ids, _ = fx.evaluate_filters(self._drop(tiers=[20000, 1200, 950],
                                                tol_noop=True), blob)
        self.assertEqual(ids, [])
        ids, _ = fx.evaluate_filters(
            self._drop(max_value_threshold=1000, tiers=[20000, 500]), blob)
        self.assertEqual(ids, [777])

    def test_drop_without_price_ranges_hides_nothing(self):
        ids, _ = fx.evaluate_filters(
            {"rcf_drop_enabled": "true", "rcf_drop_cfg": json.dumps(
                {"max_value_threshold": 100000, "price_ranges": [],
                 "whitelist": [], "tiers": []})}, BLOB)
        self.assertEqual(len(ids), 4)


class TestExportRunEndpoint(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_run_")
        patcher = mock.patch.object(state, "data_dir", lambda: self._tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        seed = mock.patch.object(core_config, "seed_from_originals", lambda: None)
        seed.start()
        self.addCleanup(seed.stop)
        core_config.ensure_ready(force=True)
        self.app = srv.create_app().test_client()

    def _stage_filters(self):
        r = self.app.post("/api/config", json={"adurite": {
            "pending_app_export": {"ids": [1, 2], "saved_at": 1,
                                   "filters": {"rcf_premium_min": "0"}}}})
        self.assertEqual(r.status_code, 200)

    def test_no_filters_staged(self):
        r = self.app.post("/api/export/run")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Choose Stage", r.get_json()["error"])

    def test_stale_or_unsupported_filters_never_broaden_the_watchlist(self):
        self._stage_filters()
        with mock.patch.object(fx, "get_blob") as page:
            stale = self.app.post("/api/export/run", json={"filters": {"rcf_premium_min": "9"}})
            self.assertEqual(stale.status_code, 409)
            self.assertIn("Catalog changed", stale.get_json()["error"])
            filters = {"rcf_native_btn_filter-button-bundle-types-shoes": "true"}
            self.app.post("/api/config", json={"adurite": {
                "snipe_item_ids": [101], "pending_app_export": {"ids": [202], "filters": filters}}})
            refused = self.app.post("/api/export/run", json={"filters": filters})
            self.assertEqual(refused.status_code, 422)
            self.assertIn("Load staged items", refused.get_json()["error"])
            self.assertEqual(core_config.ensure_ready()["adurite"]["snipe_item_ids"], [101])
            page.assert_not_called()

    def test_provider_failure_keeps_diagnostics_private(self):
        self._stage_filters()
        with mock.patch.object(fx, "get_blob", side_effect=OSError("private details")):
            response = self.app.post("/api/export/run")
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("private details", response.get_json()["error"])
        self.assertIn("Load staged items", response.get_json()["error"])

    def test_run_returns_ids(self):
        self._stage_filters()
        with mock.patch.object(fx, "get_blob", return_value=BLOB):
            r = self.app.post("/api/export/run")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["ids"], [1028606, 1031429])  # upmark >= 0


if __name__ == "__main__":
    unittest.main()
