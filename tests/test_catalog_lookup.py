"""Bulk catalog lookup endpoint + browse offset on /api/catalog/search."""
import shutil
import tempfile
import unittest
from unittest import mock

from core import catalog as core_catalog
from core import config as core_config
from core import state
from webui import server as srv

CAT = {"101": ["A", "", 900, 1000], "102": ["B", "", 800, 900],
       "103": ["C", "", 700, 800]}


class TestLookupAndOffset(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_lookup_")
        patcher = mock.patch.object(state, "data_dir", lambda: self._tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        seed = mock.patch.object(core_config, "seed_from_originals",
                                 lambda: None)
        seed.start()
        self.addCleanup(seed.stop)
        get = mock.patch("core.catalog.get_catalog", return_value=CAT)
        get.start()
        self.addCleanup(get.stop)
        provider = mock.patch("core.routility_aliases.get_items", return_value={})
        provider.start()
        self.addCleanup(provider.stop)
        # These endpoint tests own both provider fixtures. Fail even when an
        # accidental HTTP attempt is swallowed by a provider's fallback path.
        http = mock.patch("requests.sessions.Session.request",
                          side_effect=AssertionError("Catalog fixture must not make live requests"))
        self.http = http.start()
        self.addCleanup(http.stop)
        self.addCleanup(self.http.assert_not_called)
        thumbs = mock.patch("core.thumbs.fetch_thumbnails",
                            return_value={})
        thumbs.start()
        self.addCleanup(thumbs.stop)
        core_config.ensure_ready(force=True)
        self.app = srv.create_app().test_client()

    def test_bulk_lookup_returns_rows(self):
        r = self.app.post("/api/catalog/lookup", json={"ids": [101, "103"]})
        self.assertEqual(r.status_code, 200)
        rows = {row["id"]: row for row in r.get_json()["rows"]}
        self.assertEqual(sorted(rows), ["101", "103"])
        self.assertEqual(rows["101"]["name"], "A")
        self.assertEqual(rows["101"]["value"], 1000)

    def test_bulk_lookup_empty_body(self):
        r = self.app.post("/api/catalog/lookup", json={"ids": []})
        self.assertEqual(r.status_code, 400)

    def test_bulk_lookup_unknown_ids_skipped(self):
        r = self.app.post("/api/catalog/lookup", json={"ids": [999]})
        self.assertEqual(r.get_json()["rows"], [])

    def test_search_offset_pages_browse(self):
        page1 = self.app.get("/api/catalog/search?q=&limit=2").get_json()
        page2 = self.app.get("/api/catalog/search?q=&limit=2&offset=2").get_json()
        ids1 = [r["id"] for r in page1["rows"]]
        ids2 = [r["id"] for r in page2["rows"]]
        self.assertEqual(ids1, ["101", "102"])
        self.assertEqual(ids2, ["103"])

    def test_search_and_lookup_expose_routility_alias_once_per_canonical_id(self):
        meta = {"101": {"aliases": ["xyz"], "badges": [], "bundle": False},
                "102": {"aliases": ["xyz"], "badges": [], "bundle": False}}
        with mock.patch("core.routility_aliases.get_items", return_value=meta):
            result = self.app.get("/api/catalog/search?q=XYZ&limit=10").get_json()
            looked_up = self.app.post("/api/catalog/lookup", json={"ids": [101]}).get_json()
        self.assertEqual([row["id"] for row in result["rows"]], ["101", "102"])
        self.assertEqual(result["rows"][0]["search_aliases"], ["xyz"])
        self.assertEqual(looked_up["rows"][0]["search_aliases"], ["xyz"])

    def test_search_catalog_offset_unit(self):
        rows = core_catalog.search_catalog("", CAT, 1, offset=1)
        self.assertEqual([r["id"] for r in rows], ["102"])

    def test_asset_alias_does_not_leak_to_same_number_bundle(self):
        meta = {"101": {"aliases": ["xyz"], "badges": [], "bundle": False},
                "102": {"aliases": ["xyz"], "badges": [], "bundle": False}}
        with mock.patch("core.catalog.bundle_ids", return_value={"101"}), \
                mock.patch("core.routility_aliases.get_items", return_value=meta):
            result = self.app.get("/api/catalog/search?q=xyz").get_json()
            lookup = self.app.post("/api/catalog/lookup", json={"ids": [101]}).get_json()
        self.assertEqual([row["id"] for row in result["rows"]], ["102"])
        self.assertEqual(lookup["rows"][0]["search_aliases"], [])

    def test_explicit_bundle_mapping_exposes_alias_and_flags_through_routes(self):
        meta = {"101": {"aliases": ["xyz"], "badges": ["hyped"], "bundle": True}}
        with mock.patch("core.catalog.bundle_ids", return_value={"101"}), \
                mock.patch("core.routility_aliases.get_items", return_value=meta):
            result = self.app.get("/api/catalog/search?q=xyz").get_json()
            lookup = self.app.post("/api/catalog/lookup", json={"ids": [101]}).get_json()
        self.assertEqual([row["id"] for row in result["rows"]], ["101"])
        self.assertEqual(result["rows"][0]["search_aliases"], ["xyz"])
        self.assertEqual(result["rows"][0]["badges"], ["hyped"])
        self.assertEqual(lookup["rows"][0]["badges"], ["hyped"])

    def test_exact_id_and_acronyms_rank_before_partial_hits_across_pages(self):
        cat = {"1": ["First", "XYZMORE", 1, 2], "2": ["Second", "XYZ", 1, 2],
               "3": ["Third", "2", 1, 2]}
        self.assertEqual([r["id"] for r in core_catalog.search_catalog("XYZ", cat)], ["2", "1"])
        self.assertEqual([r["id"] for r in core_catalog.search_catalog("2", cat)], ["2", "3"])


class TestBundleThumbs(unittest.TestCase):
    def test_bundles_use_dedicated_endpoint(self):
        import core.thumbs as t
        calls = []

        class _Resp:
            status_code = 200

            def json(self):
                return {"data": [{"state": "Completed", "targetId": 939596,
                                  "imageUrl": "http://x/b.png"}]}

        def fake_get(url, params=None, headers=None, timeout=0):
            calls.append((url, params))
            return _Resp()

        with mock.patch.object(t, "load_cache", return_value={}), \
             mock.patch.object(t, "save_cache", lambda c: None), \
             mock.patch.object(t.requests, "get", side_effect=fake_get):
            out = t.fetch_thumbnails(["101", "939596"], bundle_ids=[939596])
        self.assertEqual(out.get("939596"), "http://x/b.png")
        self.assertEqual(len(calls), 2)  # one assets call + one bundle call
        self.assertEqual(calls[0][0], t.THUMB_URL)  # asset id stayed on /assets
        self.assertEqual(calls[1][0], t.BUNDLE_URL)  # bundle id on /bundles
        self.assertIn(("bundleIds", "939596"), calls[1][1])


if __name__ == "__main__":
    unittest.main()
