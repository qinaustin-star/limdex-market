"""Saved Discord setups stored one file per setup (core/discord_client.py +
the /api/discord/saves routes).

Setups used to be a list inside config.json, so every save rewrote the whole
config, a failed delete gave no feedback, and the load picker had to hide a
second copy of every setup inside an optgroup just to offer delete. Each setup
is its own file now, matching the Trade Bot.

The subtle one is the prune: referenced_attachments() decides which stored
image files to keep, and it used to read setups out of the config. Once setups
are files, a prune that did not read them would delete image files another
saved setup still points at.
"""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from core import config as core_config
from core import discord_client as dc
from core import state


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_setups_")
        p = mock.patch.object(state, "data_dir", lambda: self._tmp)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        seed = mock.patch.object(core_config, "seed_from_originals", lambda: None)
        seed.start()
        self.addCleanup(seed.stop)
        core_config.ensure_ready(force=True)

    def _setup(self, name, **fields):
        data = {"name": name, "created": 1, "attachments": [],
                "message": "hi", "channel_name": "#general"}
        data.update(fields)
        return dc.write_setup(name, data)


class TestNaming(_Base):
    def test_traversal_is_stripped(self):
        for bad in ("../../etc/passwd", "..\\..\\win", "/etc/shadow", "a/b"):
            got = dc.safe_setup_name(bad)
            self.assertNotIn("/", got)
            self.assertNotIn("\\", got)
            self.assertNotIn("..", got)

    def test_name_is_capped(self):
        self.assertLessEqual(len(dc.safe_setup_name("x" * 200)), 60)

    def test_blank_name_is_rejected(self):
        self.assertEqual("", dc.safe_setup_name("///"))
        with self.assertRaises(ValueError):
            dc.write_setup("///", {"a": 1})


class TestStorage(_Base):
    def test_write_then_read(self):
        self._setup("alpha", message="hello")
        self.assertEqual("hello", dc.read_setup("alpha")["message"])

    def test_read_missing_returns_none(self):
        self.assertIsNone(dc.read_setup("nope"))

    def test_list_includes_metadata(self):
        self._setup("alpha", attachments=["a.png", "b.png"])
        names = [s["name"] for s in dc.list_setups()]
        self.assertIn("alpha", names)
        self.assertEqual(2, dc.list_setups()[0]["attachments"])

    def test_rename(self):
        self._setup("alpha")
        ok, msg = dc.rename_setup("alpha", "beta")
        self.assertTrue(ok, msg)
        self.assertIsNone(dc.read_setup("alpha"))
        self.assertIsNotNone(dc.read_setup("beta"))

    def test_rename_refuses_to_clobber(self):
        self._setup("alpha")
        self._setup("beta")
        ok, msg = dc.rename_setup("alpha", "beta")
        self.assertFalse(ok)
        self.assertIn("already exists", msg)
        # nothing lost
        self.assertIsNotNone(dc.read_setup("alpha"))
        self.assertIsNotNone(dc.read_setup("beta"))

    def test_rename_to_same_name_is_allowed(self):
        self._setup("alpha")
        ok, _ = dc.rename_setup("alpha", "alpha")
        self.assertTrue(ok)
        self.assertIsNotNone(dc.read_setup("alpha"))

    def test_delete_reports_failure(self):
        ok, msg = dc.delete_setup("ghost")
        self.assertFalse(ok)
        self.assertTrue(msg)

    def test_corrupt_file_is_skipped_not_fatal(self):
        self._setup("alpha")
        with open(os.path.join(dc.setups_dir(), "broken.json"), "w") as fh:
            fh.write("{not json")
        names = [s["name"] for s in dc.list_setups()]
        self.assertIn("alpha", names)
        self.assertNotIn("broken", names)



class TestMigration(_Base):
    def _with_profiles(self, profiles):
        cfg = core_config.ensure_ready(force=True)
        cfg["discord_sender"]["profiles"] = profiles
        core_config.save_config(cfg)
        return cfg

    def test_profiles_move_to_files(self):
        cfg = self._with_profiles([
            {"name": "one", "message": "a", "attachments": []},
            {"name": "two", "message": "b", "attachments": []},
        ])
        self.assertEqual(2, dc.migrate_setups_from_config(cfg))
        self.assertEqual("a", dc.read_setup("one")["message"])
        self.assertEqual("b", dc.read_setup("two")["message"])

    def test_migration_is_idempotent(self):
        """Two apps can share one data folder; the migration must not fire
        twice or clobber the files the first run wrote."""
        cfg = self._with_profiles([{"name": "one", "message": "a"}])
        self.assertEqual(1, dc.migrate_setups_from_config(cfg))
        # a second app starts up with the same config still holding profiles
        self.assertEqual(0, dc.migrate_setups_from_config(cfg))
        self.assertEqual("a", dc.read_setup("one")["message"])

    def test_migration_does_not_touch_existing_files(self):
        self._setup("existing", message="keep me")
        cfg = self._with_profiles([{"name": "fresh", "message": "new"}])
        self.assertEqual(0, dc.migrate_setups_from_config(cfg))
        self.assertEqual("keep me", dc.read_setup("existing")["message"])
        self.assertIsNone(dc.read_setup("fresh"))

    def test_no_profiles_is_a_noop(self):
        cfg = core_config.ensure_ready(force=True)
        self.assertEqual(0, dc.migrate_setups_from_config(cfg))

    def test_unsafe_profile_name_is_sanitised(self):
        cfg = self._with_profiles([{"name": "../../escape", "message": "x"}])
        self.assertEqual(1, dc.migrate_setups_from_config(cfg))
        names = [s["name"] for s in dc.list_setups()]
        self.assertEqual(["escape"], names)


class TestPruneKeepsSetupAttachments(_Base):
    def test_attachments_of_a_saved_setup_survive_a_prune(self):
        """The trap: prune used to read setups from the config. With setups in
        files, a prune that ignored them would delete another setup's images."""
        self._setup("keeper", attachments=["keep.png"])
        cfg = core_config.ensure_ready(force=True)
        # a real file on disk that only the saved setup references
        att = dc.attachments_dir()
        for n in ("keep.png", "orphan.png"):
            with open(os.path.join(att, n), "wb") as fh:
                fh.write(b"x")
        cfg["discord_sender"]["attachments"] = []
        removed = dc.prune_attachments(cfg)
        self.assertTrue(os.path.exists(os.path.join(att, "keep.png")),
                        "prune deleted an image a saved setup still uses")
        self.assertFalse(os.path.exists(os.path.join(att, "orphan.png")))
        self.assertEqual(1, removed)

    def test_live_attachments_still_survive(self):
        cfg = core_config.ensure_ready(force=True)
        cfg["discord_sender"]["attachments"] = ["live.png"]
        core_config.save_config(cfg)
        att = dc.attachments_dir()
        with open(os.path.join(att, "live.png"), "wb") as fh:
            fh.write(b"x")
        dc.prune_attachments(cfg)
        self.assertTrue(os.path.exists(os.path.join(att, "live.png")))


class TestSetupRoutes(_Base):
    def setUp(self):
        super().setUp()
        from webui import server as srv
        self.app = srv.create_app().test_client()

    def test_list_is_empty_to_start(self):
        body = self.app.get("/api/discord/saves").get_json()
        self.assertEqual([], body["setups"])
        self.assertEqual(0, body["migrated"])

    def test_save_then_list_then_get(self):
        r = self.app.post("/api/discord/saves", json={
            "name": "alpha", "data": {"message": "hi"}})
        self.assertEqual(200, r.status_code)
        self.assertIn("alpha", [s["name"] for s in
                                self.app.get("/api/discord/saves").get_json()["setups"]])
        got = self.app.get("/api/discord/saves/alpha").get_json()
        self.assertEqual("hi", got["message"])

    def test_overwrite_without_permission_is_refused(self):
        """Silently replacing a setup was one of the original complaints."""
        self.app.post("/api/discord/saves", json={"name": "alpha", "data": {"message": "first"}})
        r = self.app.post("/api/discord/saves", json={"name": "alpha", "data": {"message": "second"}})
        self.assertEqual(409, r.status_code)
        self.assertTrue(r.get_json()["exists"])
        self.assertEqual("first", dc.read_setup("alpha")["message"])

    def test_overwrite_when_allowed(self):
        self.app.post("/api/discord/saves", json={"name": "alpha", "data": {"message": "first"}})
        r = self.app.post("/api/discord/saves", json={
            "name": "alpha", "data": {"message": "second"}, "overwrite": True})
        self.assertEqual(200, r.status_code)
        self.assertEqual("second", dc.read_setup("alpha")["message"])

    def test_bad_name_is_rejected(self):
        self.assertEqual(400, self.app.post(
            "/api/discord/saves", json={"name": "///", "data": {}}).status_code)
        self.assertEqual(400, self.app.post(
            "/api/discord/saves", json={"name": "ok", "data": "nope"}).status_code)

    def test_rename_route(self):
        self.app.post("/api/discord/saves", json={"name": "alpha", "data": {"message": "x"}})
        r = self.app.post("/api/discord/saves/rename", json={"from": "alpha", "to": "beta"})
        self.assertEqual(200, r.status_code)
        self.assertIsNone(dc.read_setup("alpha"))
        self.assertIsNotNone(dc.read_setup("beta"))

    def test_rename_collision_is_409(self):
        self.app.post("/api/discord/saves", json={"name": "alpha", "data": {}})
        self.app.post("/api/discord/saves", json={"name": "beta", "data": {}})
        r = self.app.post("/api/discord/saves/rename", json={"from": "alpha", "to": "beta"})
        self.assertEqual(409, r.status_code)
        self.assertIn("already exists", r.get_json()["error"])

    def test_delete_route(self):
        self.app.post("/api/discord/saves", json={"name": "alpha", "data": {}})
        r = self.app.delete("/api/discord/saves/alpha")
        self.assertEqual(200, r.status_code)
        self.assertIsNone(dc.read_setup("alpha"))

    def test_delete_missing_reports_404(self):
        """A silent no-op delete was the reported bug."""
        r = self.app.delete("/api/discord/saves/ghost")
        self.assertEqual(404, r.status_code)
        self.assertTrue(r.get_json()["error"])

    def test_get_missing_reports_404(self):
        self.assertEqual(404, self.app.get("/api/discord/saves/ghost").status_code)

    def test_list_migrates_then_clears_the_config_copy(self):
        cfg = core_config.ensure_ready(force=True)
        cfg["discord_sender"]["profiles"] = [{"name": "old", "message": "kept"}]
        core_config.save_config(cfg)
        body = self.app.get("/api/discord/saves").get_json()
        self.assertEqual(1, body["migrated"])
        self.assertIn("old", [s["name"] for s in body["setups"]])
        after = core_config.ensure_ready(force=True)["discord_sender"]
        self.assertEqual([], after["profiles"])

    def test_list_does_not_migrate_twice(self):
        cfg = core_config.ensure_ready(force=True)
        cfg["discord_sender"]["profiles"] = [{"name": "old", "message": "kept"}]
        core_config.save_config(cfg)
        self.assertEqual(1, self.app.get("/api/discord/saves").get_json()["migrated"])
        # config was cleared, and even if it were not, the files now exist
        self.assertEqual(0, self.app.get("/api/discord/saves").get_json()["migrated"])


if __name__ == "__main__":
    unittest.main()
