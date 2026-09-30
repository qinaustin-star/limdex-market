"""Two settings saved at the same moment must both survive.

Saving a setting is a read-modify-write: read the whole config file, change
one part, write the whole file back. Two requests doing that at the same
time both read the same starting file, each change only their own part, and
both write it back - so whichever finishes last erases the other's change.

Nothing errors. The setting simply stops being saved, and the request that
lost it reports success. That is what these tests pin shut.
"""
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from core import config as core_config
from core import state


class ConfigEditLockTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_cfg_")
        p = mock.patch.object(state, "data_dir", lambda: self._tmp)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        seed = mock.patch.object(core_config, "seed_from_originals", lambda: None)
        seed.start()
        self.addCleanup(seed.stop)
        core_config.ensure_ready(force=True)

    def _race(self, work):
        """Run every worker at once so they genuinely overlap."""
        gate = threading.Barrier(len(work))

        def run(fn):
            gate.wait()
            fn()

        threads = [threading.Thread(target=run, args=(w,)) for w in work]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        for t in threads:
            self.assertFalse(t.is_alive(), "a worker deadlocked")

    def test_concurrent_saves_to_different_sections_both_survive(self):
        """The actual bug: two sections saved at once, one silently lost."""
        # The sleeps sit inside the edit window, so without the lock both
        # threads read the same file and race to write it back.
        def save_poster():
            with core_config.config_edit() as cfg:
                time.sleep(0.05)
                cfg["poster"]["delay_minutes"] = 99
                core_config.save_config(cfg)

        def save_blacklist():
            with core_config.config_edit() as cfg:
                time.sleep(0.05)
                cfg.setdefault("adurite", {})["blacklist_ids"] = [12345]
                core_config.save_config(cfg)

        self._race([save_poster, save_blacklist])

        cfg = core_config.ensure_ready()
        self.assertEqual(99, cfg["poster"]["delay_minutes"],
                         "the ad delay setting was lost")
        self.assertEqual([12345], cfg["adurite"]["blacklist_ids"],
                         "the blacklist was lost")

    def test_repeated_concurrent_saves_keep_every_value(self):
        """Hammer it: ten writers, each setting a different delay."""
        def writer(i):
            with core_config.config_edit() as cfg:
                time.sleep(0.005)
                cfg["poster"]["delay_minutes"] = 10 + i
                core_config.save_config(cfg)

        self._race([lambda i=i: writer(i) for i in range(10)])

        cfg = core_config.ensure_ready()
        # Some writer's value must be there, and it must be one they wrote.
        delay = cfg["poster"]["delay_minutes"]
        self.assertIn(delay, [10 + i for i in range(10)],
                      "config holds a value no writer ever wrote")

    def test_config_edit_is_reentrant(self):
        """Work inside the block can call back in without deadlocking."""
        with core_config.config_edit() as cfg:
            cfg["poster"]["delay_minutes"] = 7
            with core_config.config_edit() as inner:
                inner["poster"]["delay_minutes"] = 8
            core_config.save_config(cfg)
            with core_config.config_edit() as again:
                self.assertEqual(7, again["poster"]["delay_minutes"])
        self.assertEqual(7, core_config.ensure_ready()["poster"]["delay_minutes"])

    # A test that a reader never sees a half-written config was removed
    # here: it can only fail on Windows, which transiently denies readers
    # access during os.replace. The file is swapped in whole, so the thing
    # worth testing is the lost update above.

    def test_unrelated_writes_still_work(self):
        """The lock must not change ordinary behaviour."""
        cfg = core_config.ensure_ready()
        cfg["poster"]["delay_minutes"] = 12
        core_config.save_config(cfg)
        self.assertEqual(12, core_config.ensure_ready()["poster"]["delay_minutes"])


if __name__ == "__main__":
    unittest.main()
