"""Tests for inventory/wanted UI backend: catalog search, thumbs cache,
live-inventory enrich, txt->id migration, ID-based alert matching (no network).
"""
import shutil
import tempfile
import unittest
from unittest import mock

from core import catalog, inventory, state, thumbs
from services import trade_alerter as ta


class _Resp:
    def __init__(self, payload=None, status=200):
        self._payload = payload or {}
        self.status_code = status
        self.ok = status == 200

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


CATALOG = {
    "101": ["Cool Fedora", "x", 900, 1000, "y", False],
    "102": ["Cool Fedora Clone", "x", 100, 150, "y", False],
    "103": ["Unrelated Hat", "x", 10, 20, "y", False],
    "bad": "nope",
}


class TmpData(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_inv_")
        patcher = mock.patch.object(state, "data_dir", lambda: self._tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)


class TestSearch(TmpData):
    def test_substring_cap_and_blank(self):
        rows = catalog.search_catalog("cool fedora", CATALOG, limit=100)
        self.assertEqual([r["id"] for r in rows], ["101", "102"])
        self.assertEqual(rows[0]["value"], 1000)
        self.assertEqual(rows[0]["rap"], 900)
        self.assertEqual(catalog.search_catalog("cool", CATALOG, limit=1),
                         [rows[0]])
        self.assertEqual(catalog.search_catalog("zzz", CATALOG), [])

    def test_blank_query_browses_first_rows(self):
        rows = catalog.search_catalog("", CATALOG, limit=2)
        self.assertEqual([r["id"] for r in rows], ["101", "102"])
        rows = catalog.search_catalog("  ", CATALOG, limit=100)
        self.assertEqual([r["id"] for r in rows], ["101", "102", "103"])

    def test_acronym_exact_and_prefix(self):
        cat = {"1": ["Crimson Destiny Turban", "CDT", 1, 2],
               "2": ["Tentacles Junior", "TJ", 1, 2],
               "3": ["Empyrean", "Emp", 1, 2]}
        self.assertEqual([r["id"] for r in catalog.search_catalog("cdt", cat)],
                         ["1"])
        self.assertEqual([r["id"] for r in catalog.search_catalog("TJ", cat)],
                         ["2"])
        self.assertEqual([r["id"] for r in catalog.search_catalog("em", cat)],
                         ["3"])
        # junk matches neither names nor acronyms
        self.assertEqual(catalog.search_catalog("zx", cat), [])

    def test_digit_led_acronym_and_id_search(self):
        # normalize_item_name strips digit groups ("8brc"->"brc", "8mr"->"r",
        # pure ids -> "") - acronym/id checks must use the raw query too
        cat = {"8": ["8-Bit Royal Crown", "8BRC", 1, 2],
               "9": ["8-Bit Mr. Tentacles", "8MR", 1, 2],
               "10": ["Mister Hat", "MH", 1, 2]}
        self.assertEqual([r["id"] for r in catalog.search_catalog("8brc", cat)],
                         ["8"])
        # acronym hits rank first: "8mr" must surface the acronym item even
        # though its mangled needle name-matches other rows first
        rows = catalog.search_catalog("8mr", cat)
        self.assertEqual(rows[0]["id"], "9")
        # pure-digit query hits the item id itself
        cat2 = {"10159600649": ["8-Bit Royal Crown", "8BRC", 1, 2]}
        self.assertEqual(
            [r["id"] for r in catalog.search_catalog("10159600649", cat2)],
            ["10159600649"])

    def test_name_index_first_id_wins(self):
        index = catalog.build_name_index(
            {"1": ["Same Name", "x", 1, 2], "2": ["Same Name", "x", 3, 4]})
        self.assertEqual(index, {"same name": "1"})

    def test_rare_flag_api_index_eight(self):
        cat = {
            "1": ["Rare Thing", "x", 100, 200, 200, 0, 0, -1, 1],
            "2": ["Common Thing", "x", 100, 200, 200, 0, 0, -1, -1],
            "3": ["Short Thing", "x", 100, 200],
        }
        rows = {r["id"]: r for r in catalog.search_catalog("thing", cat)}
        self.assertTrue(rows["1"]["rare"])
        self.assertFalse(rows["2"]["rare"])
        self.assertIn("3", rows)
        self.assertFalse(rows["3"]["rare"])
        entry = catalog.catalog_entry("1", cat)
        self.assertTrue(entry["rare"])
        self.assertFalse(catalog.catalog_entry("2", cat)["rare"])


class TestThumbs(TmpData):
    def _thumb_resp(self, ids):
        return _Resp({"data": [
            {"targetId": int(i), "state": "Completed",
             "imageUrl": f"https://x/{i}.png"} for i in ids]})

    def test_fetch_missing_only_and_persists(self):
        calls = []

        def fake_get(url, params=None, headers=None, timeout=None):
            ids = [v for k, v in (params or []) if k == "assetIds"]
            calls.append(ids)
            return self._thumb_resp(ids)

        merged = thumbs.fetch_thumbnails(["101", "102"], fetcher=fake_get)
        self.assertEqual(merged, {"101": "https://x/101.png",
                                 "102": "https://x/102.png"})
        self.assertEqual(calls, [["101", "102"]])
        # second call: fully cached -> no fetch
        merged2 = thumbs.fetch_thumbnails(["101", "102"],
                                          fetcher=fake_get)
        self.assertEqual(merged2, merged)
        self.assertEqual(len(calls), 1)

    def test_batches_of_fifty(self):
        calls = []

        def fake_get(url, params=None, headers=None, timeout=None):
            ids = [v for k, v in (params or []) if k == "assetIds"]
            calls.append(ids)
            return self._thumb_resp(ids)

        ids = [str(i) for i in range(51)]
        thumbs.fetch_thumbnails(ids, fetcher=fake_get)
        self.assertEqual([len(c) for c in calls], [50, 1])

    def test_misses_stay_absent(self):
        def fake_get(url, params=None, headers=None, timeout=None):
            return _Resp({"data": []})

        self.assertEqual(thumbs.fetch_thumbnails(["101"], fetcher=fake_get),
                         {})

    def test_cache_capped_on_save(self):
        old, thumbs.CACHE_MAX = thumbs.CACHE_MAX, 3
        try:
            thumbs.save_cache({str(i): f"https://x/{i}.png" for i in range(5)})
        finally:
            thumbs.CACHE_MAX = old
        self.assertEqual(len(thumbs.load_cache()), 3)

    def test_no_rewrite_when_nothing_fetched(self):
        import os
        thumbs.fetch_thumbnails(
            ["101"], fetcher=lambda *a, **k: _Resp({"data": []}))
        self.assertFalse(os.path.exists(state.store_path(thumbs.CACHE_FILE)))


class TestInventory(TmpData):
    def test_pagination_and_401(self):
        pages = [{"data": [{"assetId": 101, "name": "A"}],
                  "nextPageCursor": "c1"},
                 {"data": [{"assetId": 102, "name": "B"}],
                  "nextPageCursor": None}]

        def fake_get(url, params=None, headers=None, timeout=None):
            return _Resp(pages.pop(0))

        copies = inventory.fetch_collectibles(9, fetcher=fake_get)
        self.assertEqual(copies, [{"asset_id": "101", "name": "A",
                                  "is_on_hold": False},
                                 {"asset_id": "102", "name": "B",
                                  "is_on_hold": False}])

        def denied(url, params=None, headers=None, timeout=None):
            return _Resp({}, status=401)

        with self.assertRaises(inventory.InventoryError):
            inventory.fetch_collectibles(9, fetcher=denied)

    def test_enrich_collapses_copies(self):
        copies = [{"asset_id": "101", "name": "Cool Fedora"},
                  {"asset_id": "101", "name": "Cool Fedora"},
                  {"asset_id": "999", "name": "Unknown Thing"}]
        cards = inventory.enrich_inventory(
            copies, CATALOG, {"101": "https://x/101.png"})
        self.assertEqual(len(cards), 2)
        fedora = cards[0]
        self.assertEqual(fedora["copies"], 2)
        self.assertEqual(fedora["value"], 1000)
        self.assertEqual(fedora["rap"], 900)
        self.assertEqual(fedora["image_url"], "https://x/101.png")
        unknown = cards[1]
        self.assertEqual(unknown["value"], 0)
        self.assertEqual(unknown["image_url"], "")
        self.assertEqual(unknown["held"], 0)

    def test_enrich_counts_held(self):
        copies = [{"asset_id": "101", "name": "Cool Fedora",
                   "is_on_hold": True},
                  {"asset_id": "101", "name": "Cool Fedora",
                   "is_on_hold": False},
                  {"asset_id": "101", "name": "Cool Fedora",
                   "is_on_hold": True}]
        (card,) = inventory.enrich_inventory(copies, CATALOG, {})
        self.assertEqual(card["copies"], 3)
        self.assertEqual(card["held"], 2)


class TestMigration(TmpData):
    INDEX = {"cool fedora": "101", "wanted hat": "103"}

    def test_txt_to_ids_and_clears(self):
        cfg = {"trade_alerts": {"inventory_txt": "Cool Fedora\nNope Missing",
                                "wanted_txt": "Wanted Hat",
                                "inventory_ids": [], "wanted_ids": []}}
        done = catalog.migrate_lists(cfg, self.INDEX)
        self.assertEqual(done, {"inventory_ids": (1, 1),
                               "wanted_ids": (1, 0)})
        sec = cfg["trade_alerts"]
        self.assertEqual(sec["inventory_ids"], ["101"])
        self.assertEqual(sec["wanted_ids"], ["103"])
        self.assertEqual(sec["inventory_txt"], "")
        self.assertEqual(sec["wanted_txt"], "")

    def test_skips_when_ids_already_set(self):
        cfg = {"trade_alerts": {"inventory_txt": "Cool Fedora",
                                "inventory_ids": ["101"],
                                "wanted_txt": "", "wanted_ids": []}}
        self.assertEqual(catalog.migrate_lists(cfg, self.INDEX), {})
        self.assertEqual(cfg["trade_alerts"]["inventory_ids"], ["101"])


class TestMigrationRoute(TmpData):
    CAT = {"101": ["Cool Fedora", "CF", 900, 1000, "y", False]}
    COPIES = [{"asset_id": "101", "name": "Cool Fedora", "is_on_hold": False}]

    def _client(self, alerts):
        import shutil as _shutil
        from unittest import mock as _mock
        from core import config as core_config
        from webui import server as srv
        seed = _mock.patch.object(core_config, "seed_from_originals",
                                  lambda: None)
        seed.start()
        self.addCleanup(seed.stop)
        cfg = core_config.ensure_ready(force=True)
        cfg["poster"]["player_id"] = 7
        cfg["trade_alerts"].update(alerts)
        core_config.save_config(cfg)
        return srv.create_app().test_client()

    def _stubs(self):
        from unittest import mock as _mock
        provider = _mock.patch("core.routility_aliases.get_items", return_value={})
        provider.start()
        self.addCleanup(provider.stop)
        from core import catalog as _cat
        from core import inventory as _inv
        from core import thumbs as _th
        get = _mock.patch.object(_cat, "get_catalog", return_value=self.CAT)
        get.start()
        self.addCleanup(get.stop)
        inv = _mock.patch.object(_inv, "fetch_collectibles",
                                 return_value=self.COPIES)
        inv.start()
        self.addCleanup(inv.stop)
        th = _mock.patch.object(_th, "fetch_thumbnails", return_value={})
        th.start()
        self.addCleanup(th.stop)

    def test_paste_with_ids_set_is_kept_and_reported(self):
        self._stubs()
        client = self._client({"inventory_ids": ["101"],
                               "inventory_txt": "Cool Fedora",
                               "wanted_txt": "", "wanted_ids": []})
        body = client.get("/api/inventory").get_json()
        self.assertEqual(body["migrated"].get("pending_txt"),
                         ["inventory_txt"])
        from core import config as core_config
        sec = core_config.ensure_ready()["trade_alerts"]
        self.assertEqual(sec["inventory_txt"], "Cool Fedora")
        self.assertEqual(sec["inventory_ids"], ["101"])

    def test_unmatched_names_counted_not_silent(self):
        self._stubs()
        client = self._client({"inventory_ids": [],
                               "inventory_txt": "Cool Fedora\nNope Missing",
                               "wanted_txt": "", "wanted_ids": []})
        body = client.get("/api/inventory").get_json()
        self.assertEqual(body["migrated"]["inventory_ids"], [1, 1])
        from core import config as core_config
        sec = core_config.ensure_ready()["trade_alerts"]
        self.assertEqual(sec["inventory_txt"], "")
        self.assertEqual(sec["inventory_ids"], ["101"])


def _trade():
    def item(iid, name):
        return {"name": name, "value": 1000, "rap": 900, "id": iid,
                "is_tag": False, "is_projected": False}
    return {"id": 7, "timestamp": 1, "player_id": 42, "player_name": "Trader",
            "offer_items": [item(201, "Offered Thing")],
            "offer_value": 1000, "offer_rap": 900, "offer_robux": 0,
            "request_items": [item(101, "Cool Fedora")],
            "request_value": 1000, "request_rap": 900, "request_tags": []}


class TestIdMatching(TmpData):
    def test_inventory_id_hit(self):
        self.assertTrue(ta.should_alert_trade(_trade(), {"101"}, set(),
                                              False, False))

    def test_wanted_id_hit_on_offer(self):
        self.assertTrue(ta.should_alert_trade(_trade(), set(), {"201"},
                                              False, False))

    def test_name_lookalike_does_not_match(self):
        self.assertFalse(ta.should_alert_trade(_trade(), {"999"}, {"999"},
                                               False, False))

    def test_empty_selection_alerts_nothing(self):
        # The UI prunes picks that left the inventory and saves the empty
        # selection, so "nothing selected" must mean no match - not every ad.
        self.assertFalse(ta.should_alert_trade(_trade(), set(), set(),
                                               False, False))

    def test_pruned_last_pick_does_not_flood_alerts(self):
        trade = _trade()
        trade["request_items"].append({"name": "Other", "value": 1000,
                                      "rap": 900, "id": 102, "is_tag": False})
        trade["request_value"] = 2000
        self.assertFalse(ta.should_alert_trade(trade, set(), set(), False, False))
        self.assertEqual([], ta.matching_request_alternatives(
            trade, set(), set(), False, False, enabled=True, tolerance_pct=10))

    def test_require_all_needs_every_request_id(self):
        trade = _trade()
        trade["request_items"].append({"name": "Other", "value": 500,
                                      "rap": 400, "id": 102, "is_tag": False})
        self.assertTrue(ta.should_alert_trade(trade, {"101"}, set(),
                                              False, False))
        self.assertFalse(ta.should_alert_trade(trade, {"101"}, set(),
                                               True, False))
        self.assertTrue(ta.should_alert_trade(trade, {"101", "102"}, set(),
                                              True, False))

    def test_embed_marks_id_matches(self):
        trade = _trade()
        payload = ta._cv2_trade(trade, ta.analyze_trade(trade, 0),
                                {"101"}, {"201"}, 0, False, "u", "trade.png")
        self.assertEqual(payload["flags"], 32768)
        self.assertEqual(payload["allowed_mentions"]["users"], ["u"])
        self.assertNotIn("content", payload)


if __name__ == "__main__":
    unittest.main()
