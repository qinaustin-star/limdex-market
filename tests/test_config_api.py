"""Tests for /api/config secret masking (no network, temp data dir)."""
import shutil
import tempfile
import unittest
from unittest import mock

from core import config as core_config
from core import state
from webui import server as srv

COOKIE = "REAL-ROBLOSECURITY-VALUE"
JWT = "eyJhbGciOiJIUzI1NiJ9.payload.sig"
HOOK = "https://discord.com/api/webhooks/123/abc"


class TestConfigMasking(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_cfgapi_")
        patcher = mock.patch.object(state, "data_dir", lambda: self._tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        # the one-shot seed reads the ORIGINAL sibling scripts; block it so the
        # fixture below is what the app sees
        seed = mock.patch.object(core_config, "seed_from_originals",
                                 lambda: None)
        seed.start()
        self.addCleanup(seed.stop)
        cfg = core_config.ensure_ready(force=True)
        cfg["poster"]["roblox_cookie"] = COOKIE
        cfg["poster"]["roli_verification"] = JWT
        cfg["app"]["webhook_url"] = HOOK
        cfg["adurite"]["cookies"] = {"session": "SECRET-SESSION"}
        core_config.save_config(cfg)
        self.app = srv.create_app().test_client()

    def _get(self, url):
        return self.app.get(url).get_json()

    # ---- GET ----
    def test_plain_get_masks_secrets(self):
        body = self._get("/api/config")
        self.assertEqual(body["poster"]["roblox_cookie"], srv.MASK)
        self.assertEqual(body["poster"]["roli_verification"], srv.MASK)
        self.assertEqual(body["app"]["webhook_url"], srv.MASK)
        self.assertEqual(body["adurite"]["cookies"]["session"], srv.MASK)

    def test_plain_get_keeps_nonsecrets_readable(self):
        body = self._get("/api/config")
        self.assertEqual(body["poster"]["delay_minutes"], 24)
        self.assertEqual(body["trade_alerts"]["min_profit_percent"], 10)
        self.assertTrue(body["app"]["debug"] is False)

    def test_empty_secret_stays_empty_not_masked(self):
        body = self._get("/api/config")
        self.assertEqual(body["poster"]["webhook_url"], "")

    def test_full_returns_real_values(self):
        body = self._get("/api/config?full=1")
        self.assertEqual(body["poster"]["roblox_cookie"], COOKIE)
        self.assertEqual(body["poster"]["roli_verification"], JWT)
        self.assertEqual(body["adurite"]["cookies"]["session"], "SECRET-SESSION")

    def test_masking_does_not_mutate_stored_config(self):
        self._get("/api/config")
        self.assertEqual(core_config.ensure_ready()["poster"]["roblox_cookie"],
                         COOKIE)

    # ---- POST ----
    def _post(self, body):
        return self.app.post("/api/config", json=body)

    def _stored(self, section, key):
        return core_config.ensure_ready()[section][key]

    def test_blank_secret_leaves_stored_value(self):
        self.assertTrue(self._post({"poster": {"roli_verification": ""}}).status_code == 200)
        self.assertEqual(self._stored("poster", "roli_verification"), JWT)

    def test_mask_echo_leaves_stored_value(self):
        self._post({"poster": {"roli_verification": srv.MASK},
                    "app": {"webhook_url": srv.MASK}})
        self.assertEqual(self._stored("poster", "roli_verification"), JWT)
        self.assertEqual(self._stored("app", "webhook_url"), HOOK)

    def test_masked_cookie_dict_leaves_stored_value(self):
        self._post({"adurite": {"cookies": {"session": srv.MASK}}})
        self.assertEqual(self._stored("adurite", "cookies"),
                         {"session": "SECRET-SESSION"})

    def test_real_value_updates(self):
        self._post({"poster": {"roli_verification": "NEW-JWT"}})
        self.assertEqual(self._stored("poster", "roli_verification"), "NEW-JWT")

    def test_real_cookie_dict_updates(self):
        self._post({"adurite": {"cookies": {"session": "NEW-SESSION"}}})
        self.assertEqual(self._stored("adurite", "cookies"),
                         {"session": "NEW-SESSION"})

    def test_nonsecret_blank_still_saves(self):
        self._post({"trade_alerts": {"inventory_ids": []}})
        self.assertEqual(self._stored("trade_alerts", "inventory_ids"), [])

    def test_settings_save_shape_keeps_secrets(self):
        """The real settings payload: blank creds + changed toggles."""
        self._post({"poster": {"roli_verification": "", "player_id": 42,
                               "use_webhook": True, "exclude_hold": False},
                    "app": {"webhook_url": "", "discord_user_id": "9",
                            "debug": True, "ui_mode": True},
                    "adurite": {"cookies": {}}})
        self.assertEqual(self._stored("poster", "roli_verification"), JWT)
        self.assertEqual(self._stored("app", "webhook_url"), HOOK)
        self.assertEqual(self._stored("adurite", "cookies"),
                         {"session": "SECRET-SESSION"})
        self.assertEqual(self._stored("poster", "player_id"), 42)
        self.assertTrue(self._stored("app", "ui_mode"))


class TestMaskHelpers(unittest.TestCase):
    def test_is_masked(self):
        self.assertTrue(srv._is_masked(srv.MASK))
        self.assertTrue(srv._is_masked("\u2022\u2022"))
        self.assertFalse(srv._is_masked(""))
        self.assertFalse(srv._is_masked("real"))
        self.assertFalse(srv._is_masked(None))
        self.assertTrue(srv._is_masked({"a": srv.MASK}))
        self.assertFalse(srv._is_masked({"a": srv.MASK, "b": "real"}))
        self.assertFalse(srv._is_masked({}))

    def test_keep_secret_only_for_secret_keys(self):
        self.assertTrue(srv._keep_secret("poster", "roblox_cookie", ""))
        self.assertTrue(srv._keep_secret("poster", "roblox_cookie", None))
        self.assertFalse(srv._keep_secret("poster", "roblox_cookie", "x"))
        self.assertFalse(srv._keep_secret("poster", "player_id", None))
        self.assertFalse(srv._keep_secret("trade_alerts", "inventory_ids", []))


if __name__ == "__main__":
    unittest.main()
