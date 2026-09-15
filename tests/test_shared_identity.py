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

    def test_migration_inherits_first_legacy_values(self):
        with open(os.path.join(self._tmp, "config.json"), "w") as f:
            json.dump({
                "poster": {"webhook_url": "https://x/poster"},
                "trade_alerts": {"webhook_url": "https://x/alerts",
                                 "discord_user_id": "111"},
                "adurite": {"webhook_url": "https://x/deals",
                            "discord_user_id": "222"}}, f)
        cfg = core_config.ensure_ready()
        self.assertEqual(cfg["app"]["webhook_url"], "https://x/poster")
        self.assertEqual(cfg["app"]["discord_user_id"], "111")
        self.assertEqual(core_config.shared_webhook(cfg, "adurite"),
                         "https://x/poster")
        self.assertEqual(core_config.shared_mention(cfg, "adurite"), "111")

    def test_app_level_wins_over_legacy(self):
        cfg = {"app": {"webhook_url": "https://x/shared",
                       "discord_user_id": "999"},
               "poster": {"webhook_url": "https://x/poster"},
               "trade_alerts": {"discord_user_id": "111"}}
        self.assertEqual(core_config.shared_webhook(cfg, "poster"),
                         "https://x/shared")
        self.assertEqual(core_config.shared_mention(cfg, "trade_alerts"), "999")

    def test_legacy_fallback_when_app_empty(self):
        cfg = {"app": {"webhook_url": "", "discord_user_id": ""},
               "adurite": {"webhook_url": "https://x/deals",
                           "discord_user_id": "222"}}
        self.assertEqual(core_config.shared_webhook(cfg, "adurite"),
                         "https://x/deals")
        self.assertEqual(core_config.shared_mention(cfg, "adurite"), "222")


if __name__ == "__main__":
    unittest.main()
