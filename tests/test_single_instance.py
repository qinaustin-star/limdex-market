import ctypes
import os
import subprocess
import sys
import unittest
import uuid
from pathlib import Path

from core.single_instance import acquire


def release(handle):
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        if not kernel32.ReleaseMutex(ctypes.c_void_p(handle)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        if not kernel32.CloseHandle(ctypes.c_void_p(handle)):
            raise ctypes.WinError(ctypes.get_last_error())


@unittest.skipUnless(os.name == "nt", "Windows mutexes are required")
class SingleInstanceTests(unittest.TestCase):
    def test_app_names_are_isolated(self):
        self.assertNotEqual(r"Local\UnifiedApps.TradeBot",
                            r"Local\UnifiedApps.Rolimons")

    def test_startup_guard_precedes_config_mutation_and_has_no_kill_prompt(self):
        source = (Path(__file__).resolve().parents[1] / "main.py").read_text(
            encoding="utf-8")
        body = source.split("def main():", 1)[1].split(
            "\n\nif __name__ ==", 1)[0]
        self.assertLess(body.index("acquire("), body.index("_redirect_output_to_log()"))
        self.assertLess(body.index("acquire("), body.index("ensure_ready()"))
        self.assertNotIn("taskkill", source)

    def _acquire_for_test(self, name):
        handle = acquire(name)
        if handle:
            self.addCleanup(release, handle)
        return handle

    def test_second_process_cannot_acquire_same_app_mutex(self):
        name = rf"Local\UnifiedApps.TestMarket.{uuid.uuid4().hex}"
        # Keep the owner alive until the parent closes the pipe. Terminating
        # a virtual environment launcher can leave its Python child running.
        code = (
            "import sys; from core.single_instance import acquire; "
            "h = acquire(sys.argv[1]); "
            "print('held' if h else 'duplicate', flush=True); sys.stdin.read()"
        )
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        with subprocess.Popen([sys.executable, "-c", code, name], env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True) as owner:
            try:
                self.assertEqual(owner.stdout.readline().strip(), "held")
                self.assertIsNone(self._acquire_for_test(name))
                self.assertIsNotNone(self._acquire_for_test(name + ".other"))
            finally:
                owner.stdin.close()
                try:
                    owner.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    owner.kill()
                    raise
            self.assertEqual(owner.returncode, 0)
        self.assertIsNotNone(self._acquire_for_test(name))


if __name__ == "__main__":
    unittest.main()
