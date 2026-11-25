"""Tests for the poster daily ads counter (no network)."""
import shutil
import tempfile
import unittest
from unittest import mock

from core import state
from services import ad_poster as ap


class TestDailyCount(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_daily_")
        patcher = mock.patch.object(state, "data_dir", lambda: self._tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)

    def test_starts_at_zero_and_increments(self):
        now = 1_700_000_000.0
        self.assertEqual(ap.read_daily_count(now=now), 0)
        self.assertEqual(ap.bump_daily_count(now=now), 1)
        self.assertEqual(ap.read_daily_count(now=now), 1)
        self.assertEqual(ap.bump_daily_count(now=now + 10), 2)

    def test_window_slides_after_24h(self):
        now = 1_700_000_000.0
        ap.bump_daily_count(now=now - 25 * 3600)   # just outside the window
        ap.bump_daily_count(now=now - 23 * 3600)   # just inside the window
        self.assertEqual(ap.read_daily_count(now=now), 1)
        self.assertEqual(ap.bump_daily_count(now=now), 2)
        self.assertEqual(ap.read_daily_count(now=now + 2 * 3600), 1)
        self.assertEqual(ap.read_daily_count(now=now + 25 * 3600), 0)

    def test_each_site_has_its_own_rolling_count(self):
        now = 1_700_000_000.0
        ap.bump_daily_count(now=now)
        self.assertEqual(ap.read_daily_count(now=now, provider="routility"), 0)
        ap.bump_daily_count(now=now + 60, provider="routility")
        ap.bump_daily_count(now=now + 90, provider="routility")
        with mock.patch.object(ap.time, "time", return_value=now + ap.DAY_SECONDS + 1):
            status = ap.AdPosterService().status()
        self.assertEqual(status["daily_posted"], 0)
        self.assertEqual(status["routility_daily_posted"], 2)
        self.assertEqual(status["daily_cap"], 60)


if __name__ == "__main__":
    unittest.main()
