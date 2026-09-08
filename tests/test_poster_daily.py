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
        self.assertEqual(ap.read_daily_count(today="2026-09-08"), 0)
        self.assertEqual(ap.bump_daily_count(today="2026-09-08"), 1)
        self.assertEqual(ap.read_daily_count(today="2026-09-08"), 1)
        self.assertEqual(ap.bump_daily_count(today="2026-09-08"), 2)

    def test_rolls_over_at_midnight(self):
        ap.bump_daily_count(today="2026-09-08")
        self.assertEqual(ap.read_daily_count(today="2026-09-09"), 0)
        self.assertEqual(ap.bump_daily_count(today="2026-09-09"), 1)
        self.assertEqual(ap.read_daily_count(today="2026-09-08"), 0)


if __name__ == "__main__":
    unittest.main()
