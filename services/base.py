"""Base class for background service threads (ring log + start/stop/status)."""
import threading
import time
import traceback
from collections import deque
from contextlib import contextmanager


class BaseService:
    NAME = "base"

    def __init__(self, log_lines=500):
        self._stop_event = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._send_in_flight = False
        self._send_count = 0
        self._log = deque(maxlen=log_lines)
        self._stats = {}
        self._started_at = None
        # full cfg dict; refreshed per service cycle. {} (not None) so an
        # unstarted service stays quiet: None means "read the config file".
        self._debug_cfg = {}

    # ---- lifecycle ----
    def start(self, **run_options):
        """Spawn the thread unless one is already alive. Returns True when a
        new thread was started; False when the old one is still dying (the
        caller should say so instead of reporting a silent success)."""
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._started_at = time.time()
            self._thread = threading.Thread(
                target=self._run_guarded, kwargs=run_options, daemon=True, name=self.NAME)
            self._thread.start()
            return True

    def stop(self):
        with self._lock:
            self._stop_event.set()
            # drop the last activity line so a STOPPED badge never sits next to a
            # stale "waiting / polling" message from the previous run
            self._stats.pop("activity", None)
            if self._send_in_flight:
                self._stats["activity"] = \
                    "stopping - request already in flight"
                self.log("stopping - request already in flight")
            else:
                self.log("stop requested")

    def is_running(self):
        return bool(self._thread and self._thread.is_alive())

    @contextmanager
    def _send_boundary(self):
        with self._lock:
            admitted = not self._stop_event.is_set()
            if admitted:
                self._send_count += 1
                self._send_in_flight = True
        try:
            yield admitted
        finally:
            if admitted:
                with self._lock:
                    self._send_count -= 1
                    self._send_in_flight = self._send_count > 0

    def _run_guarded(self, **run_options):
        self.log(f"{self.NAME} started")
        try:
            self.run(**run_options)
        except Exception as e:  # keep the thread from dying silently
            self.log(f"[ERROR] {e}")
            # self.log only reaches the UI ring - without this the traceback
            # exists NOWHERE (not even app.log, via the stdout tee)
            from core.debug import event
            event(self.NAME, traceback.format_exc())
        finally:
            # a service that dies or returns mid-cycle leaves its last
            # activity line behind - the UI would show e.g. "Sending..."
            # next to a STOPPED badge until the next start
            self._stats.pop("activity", None)
        self.log(f"{self.NAME} stopped")

    def run(self):
        """Override: loop while not self._stop_event.is_set()."""
        raise NotImplementedError

    # ---- helpers ----
    def log(self, msg):
        from core.debug import scrub, event
        self._log.append(time.strftime("%H:%M:%S ") + scrub(msg))
        event(self.NAME, msg)

    def dlog(self, msg):
        """Temporary debug line -> app.log only (gated by app.debug)."""
        from core import debug as _debug
        _debug.dlog(self.NAME, msg, self._debug_cfg)

    def log_exception(self, msg):
        self.log(msg)
        from core.debug import event
        event(self.NAME, traceback.format_exc())

    def log_tail(self, n=200):
        return list(self._log)[-n:]

    def status(self):
        running = self.is_running()
        out = {"running": running,
               "phase": ("stopping" if self._stop_event.is_set()
                         else "running") if running else "stopped",
               "request_in_flight": self._send_in_flight}
        out.update(self._stats)
        return out

    def sleep(self, seconds):
        self._stop_event.wait(seconds)
