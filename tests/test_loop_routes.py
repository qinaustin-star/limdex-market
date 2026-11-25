"""Saved trade loops: /api/loops routes.

These routes had no coverage at all before, which is part of why saving a loop
felt unreliable. Two faults are pinned here:

- saving under a name that already existed silently replaced the old loop, with
  no warning and no way back
- there was no rename at all, so correcting a name meant delete and rebuild
"""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from core import config as core_config
from core import state
from webui import server as srv

HERE = os.path.dirname(os.path.abspath(__file__))


class LoopRoutesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_loops_")
        p = mock.patch.object(state, "data_dir", lambda: self._tmp)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        seed = mock.patch.object(core_config, "seed_from_originals", lambda: None)
        seed.start()
        self.addCleanup(seed.stop)
        core_config.ensure_ready(force=True)
        self.app = srv.create_app().test_client()

    def _save(self, name, trades=None):
        return self.app.post("/api/loops", json={
            "name": name, "created": 1,
            "trades": trades if trades is not None else [{"kind": "custom"}],
        })

    # ---- saving ----

    def test_save_then_list(self):
        self.assertEqual(200, self._save("alpha").status_code)
        names = [l["name"] for l in self.app.get("/api/loops").get_json()["loops"]]
        self.assertEqual(["alpha"], names)

    def test_site_saves_are_independent_and_keep_legacy_saves_loadable(self):
        rolimons = "?provider=rolimons"
        routility = "?provider=routility"
        native = [{"offering": [1]}]
        exact = [{"offering": [2], "request_robux": 100}]
        self.assertEqual(200, self._save("legacy", native).status_code)
        self.assertEqual(200, self._save("legacy-exact", exact).status_code)
        for scope, trades, legacy in ((rolimons, native, "legacy"), (routility, exact, "legacy-exact")):
            self.assertEqual(200, self.app.post("/api/loops" + scope, json={
                "name": "same", "trades": trades,
            }).status_code)
            listed = self.app.get("/api/loops" + scope).get_json()["loops"]
            self.assertEqual([legacy, "same"], [item["name"] for item in listed])
            self.assertTrue(listed[0]["legacy"])
            self.assertEqual(trades, self.app.get("/api/loops/same" + scope).get_json()["trades"])
            self.assertEqual(trades, self.app.get("/api/loops/" + legacy + scope).get_json()["trades"])
        self.assertEqual(404, self.app.get("/api/loops/legacy" + routility).status_code)
        self.assertEqual(404, self.app.get("/api/loops/legacy-exact" + rolimons).status_code)
        self.assertEqual(200, self.app.post("/api/loops", json={
            "name": "paired", "trade_loops": {"rolimons": [], "routility": native},
        }).status_code)
        self.assertEqual(404, self.app.get("/api/loops/paired" + rolimons).status_code)
        self.assertEqual(native, self.app.get("/api/loops/paired" + routility).get_json()["trades"])

        self.assertEqual(200, self.app.post("/api/loops/rename" + routility, json={
            "from": "same", "to": "only-routility",
        }).status_code)
        self.assertEqual(200, self.app.delete("/api/loops/only-routility" + routility).status_code)
        self.assertEqual(200, self.app.get("/api/loops/same" + rolimons).status_code)
        self.assertEqual(404, self.app.get("/api/loops/same" + routility).status_code)
        self.assertEqual(404, self.app.delete("/api/loops/legacy" + routility).status_code)
        self.assertEqual(200, self.app.get("/api/loops/legacy").status_code)
        self.assertEqual(400, self.app.post("/api/loops" + rolimons, json={
            "name": "exact-robux", "trades": exact,
        }).status_code)
        self.assertEqual(400, self.app.get("/api/loops?provider=invalid").status_code)

    def test_overwrite_without_consent_is_refused(self):
        """The silent replacement of a saved loop."""
        self._save("alpha", [{"kind": "custom", "offering": [1]}])
        r = self._save("alpha", [{"kind": "custom", "offering": [2]}])
        self.assertEqual(409, r.status_code)
        self.assertTrue(r.get_json()["exists"])
        # the original survived
        loop = self.app.get("/api/loops/alpha").get_json()
        self.assertEqual([{"kind": "custom", "offering": [1]}], loop["trades"])

    def test_overwrite_when_consented(self):
        self._save("alpha", [{"kind": "custom", "offering": [1]}])
        r = self.app.post("/api/loops", json={
            "name": "alpha", "created": 2, "overwrite": True,
            "trades": [{"kind": "custom", "offering": [2]}]})
        self.assertEqual(200, r.status_code)
        loop = self.app.get("/api/loops/alpha").get_json()
        self.assertEqual([{"kind": "custom", "offering": [2]}], loop["trades"])

    def test_bad_save_is_rejected(self):
        self.assertEqual(400, self.app.post(
            "/api/loops", json={"name": "x", "trades": "nope"}).status_code)
        self.assertEqual(400, self.app.post(
            "/api/loops", json={"trades": []}).status_code)

    def test_name_is_sanitised(self):
        self.assertEqual(200, self._save("../../escape").status_code)
        names = [l["name"] for l in self.app.get("/api/loops").get_json()["loops"]]
        self.assertEqual(["escape"], names)
        # and nothing escaped the folder
        self.assertFalse(os.path.exists(os.path.join(
            os.path.dirname(self._tmp), "escape.json")))

    # ---- rename ----

    def test_rename(self):
        self._save("alpha")
        r = self.app.post("/api/loops/rename", json={"from": "alpha", "to": "beta"})
        self.assertEqual(200, r.status_code)
        self.assertEqual(404, self.app.get("/api/loops/alpha").status_code)
        self.assertEqual(200, self.app.get("/api/loops/beta").status_code)

    def test_rename_refuses_to_clobber(self):
        self._save("alpha")
        self._save("beta")
        r = self.app.post("/api/loops/rename", json={"from": "alpha", "to": "beta"})
        self.assertEqual(409, r.status_code)
        self.assertIn("already exists", r.get_json()["error"])
        # both survived
        self.assertEqual(200, self.app.get("/api/loops/alpha").status_code)
        self.assertEqual(200, self.app.get("/api/loops/beta").status_code)

    def test_rename_to_same_name_is_allowed(self):
        self._save("alpha")
        r = self.app.post("/api/loops/rename", json={"from": "alpha", "to": "alpha"})
        self.assertEqual(200, r.status_code)

    def test_rename_missing_source_is_404(self):
        r = self.app.post("/api/loops/rename", json={"from": "ghost", "to": "x"})
        self.assertEqual(404, r.status_code)

    def test_rename_bad_args_rejected(self):
        self.assertEqual(400, self.app.post(
            "/api/loops/rename", json={"from": "a"}).status_code)

    # ---- delete ----

    def test_delete(self):
        self._save("alpha")
        self.assertEqual(200, self.app.delete("/api/loops/alpha").status_code)
        self.assertEqual(404, self.app.get("/api/loops/alpha").status_code)

    def test_delete_missing_reports_404(self):
        r = self.app.delete("/api/loops/ghost")
        self.assertEqual(404, r.status_code)
        self.assertTrue(r.get_json()["error"])


class LoopUiWiringTest(unittest.TestCase):
    """The page half. Behaviour lives in inline script, so this asserts the
    handlers exist, are wired, and no longer use the old arming."""

    def setUp(self):
        with open(os.path.join(HERE, "..", "webui", "templates", "index.html"),
                  encoding="utf-8") as fh:
            self.html = fh.read()

    def _fn(self, name):
        start = self.html.index("function %s(" % name)
        return self.html[start:self.html.index("\n}", start)]

    def test_save_controls_live_in_the_row_not_a_modal(self):
        """Name field + Save sit in the main row; there is no save popup."""
        self.assertIn('id="loopSaveName"', self.html)
        self.assertIn('onclick="saveLoop()"', self.html)
        self.assertNotIn('id="saveOverlay"', self.html)

    def test_save_refuses_an_accidental_overwrite(self):
        """Reusing an existing name asks before it replaces; the submit still
        sends the explicit overwrite flag."""
        body = self._fn("saveLoop")
        self.assertIn("await askOk(", body)
        sub = self._fn("loopSubmitSave")
        self.assertIn("r.status === 409", sub)
        self.assertIn("overwrite", sub)

    def test_delete_uses_a_visible_confirm(self):
        body = self._fn("loopDeleteSave")
        self.assertIn("await askOk(", body)
        self.assertNotIn("dataset.armed", body,
                         "the two-click arming was invisible on screen")

    def test_delete_reports_failure(self):
        body = self._fn("loopDeleteSave")
        self.assertIn("if(!r.ok)", body)

    def test_saves_dropdown_carries_rename_and_delete_on_its_items(self):
        """Rename and Delete are inside the selector, on each item - never
        buttons beside the selector."""
        body = self._fn("makeSavePicker")
        self.assertIn('setAttribute("aria-label", "Rename "', body)
        self.assertIn('setAttribute("aria-label", "Delete "', body)
        self.assertIn("beginRename", body)
        self.assertIn("cfg.onRename", body)
        self.assertIn("cfg.onDelete", body)

    def test_picker_is_wired_for_loops(self):
        self.assertIn('id="loopSaveDD"', self.html)
        self.assertIn('makeSavePicker("loopSaveDD"', self.html)
        self.assertIn("return loopSubmitRename(s, d,", self.html)
        self.assertIn("loopDeleteSave", self.html)

    def test_save_name_and_named_picker_share_the_row(self):
        self.assertIn('class="ddsel combo" id="loopSaveDD"', self.html)
        self.assertIn("loadLoop($('loopSel').value)", self.html)
        self.assertIn('id="loopSel"', self.html)
        self.assertIn('id="loopSaveName" placeholder="Save name" aria-label="Save name"', self.html)
        self.assertNotIn("savePickReplace", self.html)


if __name__ == "__main__":
    unittest.main()
