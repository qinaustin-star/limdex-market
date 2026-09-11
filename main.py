"""Rolimons App entry point.

Starts the Flask server on a free port (5100 preferred, scans upward on
conflict - distinct from the Unified App's 5000 base so both can run at
once), then opens the pywebview window pointing at it.
"""
import logging
import os
import socket
import sys
import threading
import time

from webui.server import create_app


class _Tee:
    """Write to both the log file and the original console stream, so the
    launch window mirrors app.log. Dead streams are skipped silently."""
    def __init__(self, *streams):
        self._streams = streams

    def write(self, data):
        for s in self._streams:
            try:
                s.write(data)
            except Exception:
                pass

    def flush(self):
        for s in self._streams:
            try:
                s.flush()
            except Exception:
                pass


def _redirect_output_to_log():
    """Mirror stdout/stderr into app.log NEXT TO THE APP (exe dir or source root).
    Overwrites every launch ('w') so it always reflects the latest run.
    The console keeps working too - both streams get every line."""
    try:
        if getattr(sys, "frozen", False):
            base = os.path.dirname(sys.executable)
        else:
            base = os.path.dirname(os.path.abspath(__file__))
        log_path = os.path.join(base, "app.log")
        log_file = open(log_path, "w", buffering=1, encoding="utf-8", errors="replace")
        sys.stdout = _Tee(sys.stdout, log_file)
        sys.stderr = _Tee(sys.stderr, log_file)
        print(f"=== Run started {time.strftime('%Y-%m-%d %H:%M:%S')} ===")
    except Exception:
        pass  # never block startup over logging


def _free_port(start=5100):
    for port in range(start, start + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError("no free port found")


def _fatal(msg):
    """Startup cannot continue (no port, no backend). The windowed exe shows
    no console, so surface it: log file first, then a native message box."""
    try:
        print(f"FATAL: {msg}")
    except Exception:
        pass
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, msg, "Rolimons App - startup failed", 0x10)
    except Exception:
        pass
    raise SystemExit(1)


def main():
    _redirect_output_to_log()
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    from core import config as core_config
    try:
        cfg = core_config.ensure_ready()
    except Exception as e:
        _fatal(f"config is unreadable: {e}")
    port = _free_port(5100)
    print(f"Rolimons App on port {port} "
          f"(debug={'ON' if cfg.get('app', {}).get('debug') else 'off'})")
    app = create_app()
    try:
        # bind in the MAIN thread: a probe-then-bind race (or a second
        # instance grabbing the port) raises here, before the window opens —
        # not as a silent traceback in a dead daemon thread
        from werkzeug.serving import make_server
        server = make_server("127.0.0.1", port, app, threaded=True)
    except Exception as e:
        _fatal(f"could not start the local server on port {port}: {e}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(1)  # give Flask a moment before the window opens

    try:
        import webview
        webview.create_window("Rolimons App", f"http://127.0.0.1:{port}",
                              width=1280, height=860, resizable=True)
        webview.start()
    except ImportError:
        print(f"pywebview not available - server running at http://127.0.0.1:{port}")
        while True:
            time.sleep(3600)
    except Exception as e:
        _fatal(f"could not open the app window: {e}")


if __name__ == "__main__":
    main()
