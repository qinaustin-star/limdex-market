"""Tests for UI-mode status cards (no network, no file writes)."""
import unittest

from core import config as core_config
from services import adurite_deals as deals_mod
from services import ad_poster as poster_mod
from services import trade_alerter as alerts_mod


class TestUiModeDefault(unittest.TestCase):
    def test_default_is_off(self):
        self.assertFalse(core_config._DEFAULTS["app"]["ui_mode"])


class TestActivityInStatus(unittest.TestCase):
    def test_activity_flows_through_status(self):
        for svc in (poster_mod.AdPosterService(),
                    alerts_mod.TradeAlertsService(),
                    deals_mod.DealsService()):
            svc._stats["activity"] = "Posting ad 1/3: Cool Hat"
            status = svc.status()
            self.assertEqual(status["activity"], "Posting ad 1/3: Cool Hat")

    def test_activity_absent_until_set(self):
        svc = deals_mod.DealsService()
        self.assertNotIn("activity", svc.status())


if __name__ == "__main__":
    unittest.main()
