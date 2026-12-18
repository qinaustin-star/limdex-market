"""Blacklist: /api/blacklist endpoint + fetch_valued_items filter."""
import shutil
import tempfile
import unittest
from unittest import mock

from core import config as core_config
from core import state
import adurite_api as aa
from webui import server as srv


class TestBlacklistEndpoint(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_bl_")
        patcher = mock.patch.object(state, "data_dir", lambda: self._tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        seed = mock.patch.object(core_config, "seed_from_originals",
                                 lambda: None)
        seed.start()
        self.addCleanup(seed.stop)
        core_config.ensure_ready(force=True)
        self.app = srv.create_app().test_client()

    def _stored(self):
        return core_config.ensure_ready()["adurite"]["blacklist_ids"]

    def test_adds_and_saves(self):
        r = self.app.post("/api/blacklist",
                          data={"item_id": "42", "name": "Dominus"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._stored(), [42])
        self.assertIn("Blacklisted", r.get_data(as_text=True))
        self.assertIn("Dominus", r.get_data(as_text=True))

    def test_idempotent(self):
        self.app.post("/api/blacklist", data={"item_id": "42"})
        r = self.app.post("/api/blacklist",
                          data={"item_id": "42", "name": "Dominus"})
        self.assertEqual(self._stored(), [42])
        self.assertIn("Already blacklisted", r.get_data(as_text=True))

    def test_picker_edits_preserve_concurrent_alert_additions_and_removals(self):
        self.app.post("/api/blacklist", data={"item_id": "42"})
        self.app.post("/api/blacklist", data={"item_id": "99"})
        patch = {"adurite": {"blacklist_previous": [42, 51], "blacklist_ids": [51, 63]}}
        response = self.app.post("/api/config", json=patch)
        self.assertEqual(response.get_json(), {"ok": True, "blacklist_ids": [99, 63]})
        self.assertEqual(self._stored(), [99, 63])
        self.assertNotIn("blacklist_previous", core_config.ensure_ready()["adurite"])
        patch["adurite"]["blacklist_ids"] = [True]
        self.assertEqual(self.app.post("/api/config", json=patch).status_code, 400)
        self.assertEqual(self._stored(), [99, 63])

    def test_get_is_read_only(self):
        # Discord unfurls links in messages: a GET must never mutate.
        r = self.app.get("/api/blacklist?item_id=42&name=Dominus")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._stored(), [])
        self.assertIn("method='post'", r.get_data(as_text=True))

    def test_cross_site_post_blocked(self):
        r = self.app.post("/api/blacklist", data={"item_id": "42"},
                          headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self._stored(), [])

    def test_foreign_host_blocked(self):
        r = self.app.post("/api/blacklist", data={"item_id": "42"},
                          base_url="http://evil.example")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self._stored(), [])

    def test_bad_item_id_rejected(self):
        r = self.app.get("/api/blacklist?item_id=abc")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self._stored(), [])

    def test_missing_item_id_rejected(self):
        r = self.app.get("/api/blacklist")
        self.assertEqual(r.status_code, 400)


class TestValuedBlacklist(unittest.TestCase):
    CAT = {"101": ["A", "", 900, 1000], "102": ["B", "", 800, 900],
           "103": ["C", "", 700, 800]}

    def _fetch(self, **kw):
        return aa.fetch_valued_items(
            snipe_mode=kw.pop("snipe_mode", False),
            blacklist_ids=kw.pop("blacklist_ids", ()), **kw)

    def setUp(self):
        get = mock.patch("core.catalog.get_catalog", return_value=self.CAT)
        get.start()
        self.addCleanup(get.stop)

    def test_blacklisted_dropped_value_mode(self):
        valued = self._fetch(min_value=0, blacklist_ids=[102])
        self.assertIn("101", valued)
        self.assertNotIn("102", valued)
        self.assertIn("103", valued)

    def test_blacklisted_dropped_snipe_mode(self):
        valued = self._fetch(snipe_mode=True, snipe_ids=[101, 102],
                             blacklist_ids=[102])
        self.assertEqual(list(valued), ["101"])

    def test_no_blacklist_keeps_all(self):
        valued = self._fetch(min_value=0)
        self.assertEqual(sorted(valued), ["101", "102", "103"])


if __name__ == "__main__":
    unittest.main()
