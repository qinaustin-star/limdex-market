"""Tests for shared webhook/mention migration + resolution (no network)."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from core import config as core_config
from core import state


class SharedIdentity(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_cfg_")
        patcher = mock.patch.object(state, "data_dir", lambda: self._tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)

    def test_migration_keeps_section_webhooks(self):
        with open(os.path.join(self._tmp, "config.json"), "w") as f:
            json.dump({
                "poster": {"webhook_url": "https://x/poster"},
                "trade_alerts": {"webhook_url": "https://x/alerts",
                                 "discord_user_id": "111"},
                "adurite": {"webhook_url": "https://x/deals",
                            "discord_user_id": "222"}}, f)
        cfg = core_config.ensure_ready()
        # Webhooks are per-service now: nothing consolidates into app.
        self.assertFalse(cfg["app"].get("webhook_url"))
        self.assertEqual(cfg["app"]["discord_user_id"], "111")
        self.assertEqual(core_config.shared_webhook(cfg, "poster"),
                         "https://x/poster")
        self.assertEqual(core_config.shared_webhook(cfg, "trade_alerts"),
                         "https://x/alerts")
        self.assertEqual(core_config.shared_webhook(cfg, "adurite"),
                         "https://x/deals")
        self.assertEqual(core_config.shared_mention(cfg, "adurite"), "222")

    def test_section_wins_over_shared(self):
        cfg = {"app": {"webhook_url": "https://x/shared",
                       "discord_user_id": "999"},
               "poster": {"webhook_url": "https://x/poster"},
               "trade_alerts": {"discord_user_id": "111"}}
        self.assertEqual(core_config.shared_webhook(cfg, "poster"),
                         "https://x/poster")
        self.assertEqual(core_config.shared_mention(cfg, "trade_alerts"), "111")

    def test_shared_fallback_when_section_empty(self):
        cfg = {"app": {"webhook_url": "https://x/shared",
                       "discord_user_id": "999"},
               "adurite": {"webhook_url": "", "discord_user_id": ""}}
        self.assertEqual(core_config.shared_webhook(cfg, "adurite"),
                         "https://x/shared")
        self.assertEqual(core_config.shared_mention(cfg, "adurite"), "999")

    def test_legacy_fallback_when_app_empty(self):
        cfg = {"app": {"webhook_url": "", "discord_user_id": ""},
               "adurite": {"webhook_url": "https://x/deals",
                           "discord_user_id": "222"}}
        self.assertEqual(core_config.shared_webhook(cfg, "adurite"),
                         "https://x/deals")
        self.assertEqual(core_config.shared_mention(cfg, "adurite"), "222")

    def test_ping_toggles_seed(self):
        # Fresh config: toggles start off (no mention id to ping anyway).
        cfg = core_config.ensure_ready(force=True)
        self.assertFalse(cfg["app"]["ping_wanted"])
        self.assertFalse(cfg["app"]["ping_generic"])
        # Existing users keep their unconditional ping via True seeds.
        with open(os.path.join(self._tmp, "config.json"), "w") as f:
            json.dump({"app": {"discord_user_id": "999"}}, f)
        cfg = core_config.ensure_ready()
        self.assertTrue(cfg["app"]["ping_wanted"])
        self.assertTrue(cfg["app"]["ping_generic"])
        # An explicit saved False is never overridden.
        with open(os.path.join(self._tmp, "config.json"), "w") as f:
            json.dump({"app": {"discord_user_id": "999",
                               "ping_wanted": False}}, f)
        cfg = core_config.ensure_ready(force=True)
        self.assertFalse(cfg["app"]["ping_wanted"])


if __name__ == "__main__":
    unittest.main()
