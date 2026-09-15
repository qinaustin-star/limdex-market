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


if __name__ == "__main__":
    unittest.main()
