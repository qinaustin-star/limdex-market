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

    def test_adds_defaults_on_and_persists_off_with_ranges(self):
        self.assertTrue(self._get("/api/config")["trade_alerts"]["include_requesting_adds"])
        filters = {"101": {"min": 30000, "max": None}}
        response = self._post({"trade_alerts": {
            "include_requesting_adds": False, "value_filters": filters}})
        self.assertEqual(response.status_code, 200)
        saved = core_config.ensure_ready()["trade_alerts"]
        self.assertFalse(saved["include_requesting_adds"])
        self.assertEqual(saved["value_filters"], filters)
        self._post({"trade_alerts": {"value_filters": {}}})
        saved = core_config.ensure_ready()["trade_alerts"]
        self.assertEqual(saved["value_filters"], {})
        self.assertFalse(saved["include_requesting_adds"])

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


    def test_null_clears_shared_webhook_only(self):
        self.assertTrue(self._post({"app": {"webhook_url": None}}).status_code == 200)
        self.assertIsNone(self._stored("app", "webhook_url"))
        # null anywhere else still means "keep stored"
        self._post({"poster": {"roli_verification": "NEW-JWT"}})
        self.assertTrue(self._post({"poster": {"roli_verification": None}}).status_code == 200)
        self.assertEqual(self._stored("poster", "roli_verification"), "NEW-JWT")

    def test_plain_text_post_is_rejected(self):
        # no force=True: a cross-site text/plain POST must not parse as JSON
        r = self.app.post("/api/config", data='{"poster": {}}',
                          content_type="text/plain")
        self.assertEqual(r.status_code, 400)


class TestServiceStart(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_cfgapi_")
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
        from services.registry import registry
        self.svc = registry.get("poster")

    def test_start_reports_already_running(self):
        with mock.patch.object(self.svc, "start", return_value=False), \
             mock.patch.object(self.svc, "is_running", return_value=True):
            r = self.app.post("/api/poster/start")
        self.assertEqual(r.status_code, 409)
        self.assertIn("already running", r.get_json()["error"])

    def test_start_reports_dying_thread(self):
        with mock.patch.object(self.svc, "start", return_value=False), \
             mock.patch.object(self.svc, "is_running", return_value=False):
            r = self.app.post("/api/poster/start")
        self.assertEqual(r.status_code, 409)
        self.assertIn("still stopping", r.get_json()["error"])


class TestLifecycle(unittest.TestCase):
    def test_start_returns_bool(self):
        from services.base import BaseService

        class _Slow(BaseService):
            NAME = "slow"

            def run(self):
                self._stop_event.wait(30)

        svc = _Slow()
        self.assertTrue(svc.start())
        try:
            self.assertFalse(svc.start())
        finally:
            svc.stop()

    def test_stop_clears_activity(self):
        from services.base import BaseService
        svc = BaseService()
        svc._stats["activity"] = "Polling…"
        svc.stop()
        self.assertNotIn("activity", svc._stats)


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
        # explicit null clears the shared webhook (Clear button), nowhere else
        self.assertFalse(srv._keep_secret("app", "webhook_url", None))


if __name__ == "__main__":
    unittest.main()
