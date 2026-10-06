"""Rolimons App entry point.

Runs the Flask server on the FIXED port 5100 (the extension's App Export and
Discord blacklist links hardcode it), then opens the pywebview window pointing
at it.
"""
import ctypes
import logging
import os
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


_HT = {"left": 10, "right": 11, "top": 12, "topleft": 13, "topright": 14,
       "bottom": 15, "bottomleft": 16, "bottomright": 17}
_WM_NCLBUTTONDOWN = 0xA1
_HTCAPTION = 2


def _hwnd(window):
    handle = window.native.Handle
    return int(handle.ToInt64()) if hasattr(handle, "ToInt64") else int(handle)


def _wait_for_native(window):
    for _ in range(50):
        if getattr(window, "native", None) is not None:
            return True
        time.sleep(0.1)
    return False


_rc_state = {"t": 0.0, "timer": None}


def _round_corners_soon(window):
    """SetWindowRgn each tick adds stutter - re-apply at most every 250 ms."""
    now = time.monotonic()
    if now - _rc_state["t"] >= 0.25:
        _rc_state["t"] = now
        _round_corners(window)
        return
    t = _rc_state.get("timer")
    if t:
        t.cancel()
    _rc_state["timer"] = threading.Timer(0.25, _round_corners, args=(window,))
    _rc_state["timer"].daemon = True
    _rc_state["timer"].start()


def _round_corners(window, radius=12):
    """SetWindowRgn so the frameless window has rounded edges (cleared when maximized)."""
    try:
        form = window.native
        ncrp = ctypes.c_int(2)  # DWMWA_NCRENDERING_POLICY = disabled: no 1px DWM line
        ctypes.windll.dwmapi.DwmSetWindowAttribute(_hwnd(window), 2,
                                                   ctypes.byref(ncrp), ctypes.sizeof(ncrp))
        if form.WindowState.ToString() == "Maximized":
            ctypes.windll.user32.SetWindowRgn(_hwnd(window), None, True)
            return
        size = form.ClientSize
        rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, size.Width + 1, size.Height + 1,
                                                     radius * 2, radius * 2)
        ctypes.windll.user32.SetWindowRgn(_hwnd(window), rgn, True)
    except Exception:
        pass


def _gui_invoke(window, fn):
    """Run fn on the WinForms GUI thread. js_api and pystray callbacks arrive
    on worker threads; window operations belong on the GUI thread."""
    try:
        form = window.native
        from System import Action
        if form.InvokeRequired:
            form.Invoke(Action(fn))
        else:
            fn()
    except Exception:
        fn()


def _is_minimized(window):
    try:
        return window.native.WindowState.ToString() == "Minimized"
    except Exception:
        return False


def _native_loop(window, hit):
    """Hand off to Windows' own move/resize loop - smooth, unlike a JS drag.
    Runs on the GUI thread via form.Invoke: the js_api bridge calls us on a
    worker thread, but the mouse capture lives on the GUI thread."""
    def run():
        try:
            ctypes.windll.user32.ReleaseCapture()
            ctypes.windll.user32.SendMessageW(_hwnd(window), _WM_NCLBUTTONDOWN, hit, 0)
        except Exception:
            import traceback
            traceback.print_exc()
    _gui_invoke(window, run)


class WindowApi:
    """Bridge for the custom title bar (the window is frameless)."""

    def __init__(self):
        self._window = None
        self._maximized = False

    def minimize(self):
        self._window.minimize()

    def toggle_maximize(self):
        if self._maximized:
            self._window.restore()
            self._maximized = False
        else:
            self._window.maximize()
            self._maximized = True
        time.sleep(0.3)
        _round_corners(self._window)
        return self._maximized

    def close(self):
        self._window.destroy()

    def hide_to_tray(self):
        self._window.hide()
        _tray_notify_once()

    def drag(self):
        _native_loop(self._window, _HTCAPTION)

    def resize(self, edge):
        _native_loop(self._window, _HT.get(edge, 15))


def _tray_image():
    """Authored tray glyph: accent tile + R. The app ships no .ico asset."""
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2, 2, 61, 61], radius=14, fill=(41, 151, 255, 255))
    try:
        font = ImageFont.truetype("segoeuib.ttf", 38)
    except Exception:
        font = ImageFont.load_default()
    d.text((32, 33), "R", font=font, fill="white", anchor="mm")
    return img


_TRAY_SERVICES = [("poster", "Ad Poster"), ("alerts", "Trade Alerts"),
                  ("deals", "Adurite Deals"), ("dsender", "Discord Sender")]
_tray_icon = None
_tray_thread = None
_tray_notified = False


def _stop_tray():
    """Delete the icon BEFORE the process dies: pystray's stop() only posts the
    delete to its own thread, and daemon threads get killed mid-cleanup, which
    is what leaves the ghost icon in the notification area."""
    if _tray_icon is not None:
        _tray_icon.stop()
    # joining the current thread raises RuntimeError - happens when a tray
    # menu callback (Quit) triggers the close and this runs ON the tray thread
    if _tray_thread is not None and _tray_thread is not threading.current_thread():
        _tray_thread.join(timeout=2)


def _svc_needs_setup(name):
    """True when Start would do nothing until the user configures something.
    alerts/deals legitimately run unconfigured (show-all / watch-all)."""
    try:
        from core import config as core_config
        cfg = core_config.ensure_ready()
        if name == "dsender":
            return not (cfg.get("discord_sender", {}).get("token") or "").strip()
        if name == "poster":
            p = cfg.get("poster", {})
            return not p.get("player_id") or not p.get("trade_loop")
    except Exception:
        pass
    return False


def _tray_notify_once():
    global _tray_notified
    if _tray_notified or _tray_icon is None:
        return
    _tray_notified = True
    try:
        _tray_icon.notify("Still running in the tray - right-click for controls",
                          "Rolimons App")
    except Exception:
        pass


def _start_tray(window):
    """System-tray icon + right-click service controls. Returns the icon or None."""
    global _tray_icon, _tray_thread
    try:
        import pystray
        from services.registry import registry
    except Exception:
        return None

    def svc_click(name):
        def cb(icon, item):
            svc = registry.get(name)
            if svc and svc.is_running():
                svc.stop()
                return
            # can't start without config - bring the user to that tab instead
            if _svc_needs_setup(name):
                show_app(icon, item)
                window.evaluate_js(
                    f"showTab('{name}', document.querySelector"
                    f"(\"button[data-tab='{name}']\"))")
                return
            if svc:
                svc.start()
        return cb

    def svc_label(name, label):
        return lambda item: (label +
            ("  ⚠ needs setup" if not (registry.get(name) and
                registry.get(name).is_running()) and _svc_needs_setup(name)
             else ""))

    def running(name):
        return lambda item: bool(registry.get(name)
                                 and registry.get(name).is_running())

    def show_app(icon, item):
        window.show()
        # restore() forces WindowState.Normal - only unminimize, never
        # clobber a window that was maximized when it was hidden
        if _is_minimized(window):
            window.restore()

    def quit_app(icon, item):
        # destroy() must run on the GUI thread; calling Close() from the tray
        # thread also makes _stop_tray join its own thread
        _gui_invoke(window, window.destroy)

    menu = pystray.Menu(
        pystray.MenuItem("Show Rolimons App", show_app, default=True),
        pystray.Menu.SEPARATOR,
        *[pystray.MenuItem(svc_label(name, label), svc_click(name),
                          checked=running(name))
          for name, label in _TRAY_SERVICES],
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit", quit_app),
    )
    icon = pystray.Icon("rolimons", _tray_image(), "Rolimons App", menu)
    _tray_thread = threading.Thread(target=icon.run, daemon=True)
    _tray_thread.start()
    _tray_icon = icon
    threading.Thread(target=_tray_menu_watchdog, args=(icon,), daemon=True).start()
    return icon


def _tray_menu_watchdog(icon):
    """Rebuild the menu when service run-states change. pystray only rebuilds
    after its own clicks, so checkmarks go stale when services are toggled
    from the web UI. Rebuild only on state CHANGE - an unconditional rebuild
    can destroy a menu the user currently has open."""
    last = None
    while True:
        try:
            from services.registry import registry
            states = tuple(
                (bool(registry.get(n) and registry.get(n).is_running()),
                 _svc_needs_setup(n))
                for n, _ in _TRAY_SERVICES)
            if states != last and _tray_thread.is_alive():
                icon.update_menu()
            last = states
        except Exception:
            pass
        time.sleep(1)


def _port_owner_pids(port):
    """PIDs holding a TCP listener on `port` (netstat -ano parse)."""
    import subprocess
    try:
        out = subprocess.check_output(["netstat", "-ano", "-p", "TCP"],
                                      text=True, timeout=15)
    except Exception:
        return []
    pids = set()
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 5 and f[0] == "TCP" and f[1].endswith(f":{port}") \
                and f[3].startswith("LISTEN"):
            try:
                pids.add(int(f[-1]))
            except ValueError:
                pass
    return sorted(pids)


def _offer_kill_port_owner(port, title):
    """A stale copy can keep the port after its window is gone (tray ghost,
    zombie webview). Offer to close it instead of just failing. Returns True
    if the user agreed and the kill was issued."""
    pids = [p for p in _port_owner_pids(port) if p != os.getpid()]
    if not pids:
        return False
    choice = ctypes.windll.user32.MessageBoxW(
        0,
        "Another copy of the app may still be running in the background "
        f"(PID {', '.join(map(str, pids))} is holding port {port}).\n\n"
        "Close it and continue?",
        title, 0x24)  # MB_YESNO | question icon
    if choice != 6:  # IDYES
        return False
    import subprocess
    for pid in pids:
        subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"],
                       capture_output=True)
    time.sleep(0.5)
    return True


def main():
    _redirect_output_to_log()
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    from core import config as core_config
    try:
        cfg = core_config.ensure_ready()
    except Exception as e:
        _fatal(f"config is unreadable: {e}")
    port = 5100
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
        if _offer_kill_port_owner(port, "Rolimons App - already running?"):
            try:
                server = make_server("127.0.0.1", port, app, threaded=True)
            except Exception as e2:
                _fatal(f"could not start the local server on port {port}: {e2}")
        else:
            _fatal(f"could not start the local server on port {port}: {e}")
    threading.Thread(target=server.serve_forever, daemon=True).start()

    # warm heavy lazy imports off the request path: discord.py-self alone is
    # ~0.7s and the first catalog fetch ~0.4s of live API - run them while the
    # window opens instead of billing them to the user's first clicks
    def _warm_imports():
        try:
            import core.discord_client  # noqa: F401
        except Exception:
            pass
        try:
            from core import catalog
            catalog.get_catalog()
        except Exception:
            pass
    threading.Thread(target=_warm_imports, daemon=True).start()

    time.sleep(1)  # give Flask a moment before the window opens

    try:
        import webview
        api = WindowApi()
        window = webview.create_window("Rolimons App", f"http://127.0.0.1:{port}",
                                       width=1280, height=860, resizable=True,
                                       frameless=True, easy_drag=False, min_size=(960, 600),
                                       shadow=False, js_api=api)
        api._window = window
        tray = _start_tray(window)
        if tray:
            window.events.closed += _stop_tray
            import atexit
            atexit.register(_stop_tray)
        window.events.shown += lambda: _round_corners(window)
        window.events.maximized += lambda: _round_corners(window)
        window.events.restored += lambda: _round_corners(window)
        window.events.resized += lambda: _round_corners_soon(window)

        def _boot():
            if not _wait_for_native(window):
                return
            _round_corners(window)

        # WebView2 occasionally opens on a blank page - the initial navigation
        # is dropped during init, and setting Source back to the SAME url can
        # be a no-op. Escalate: in-renderer navigation, then a cache-busted
        # load_url, then a one-time process restart for a fresh renderer.
        def _page_watchdog():
            base = f"http://127.0.0.1:{port}"
            time.sleep(5)
            window.events.loaded.wait(8)

            def _has_dom():
                try:
                    return bool(window.evaluate_js(
                        "!!(document.body && document.body.children.length)"))
                except Exception:
                    return False

            if _has_dom():
                return
            print("window opened on a blank page - reloading")
            try:  # renderer alive but native nav dropped - steer it from JS
                window.evaluate_js(f"location.href='{base}/?blankfix=1'")
            except Exception:
                pass
            time.sleep(3)
            if _has_dom():
                return
            try:  # a DIFFERENT url forces WebView2 to actually navigate
                window.load_url(f"{base}/?blankfix=2")
            except Exception as e:
                print("blank-page reload failed:", e)
            time.sleep(4)
            if _has_dom():
                return
            try:  # for the log: is Flask even answering - renderer vs backend
                import urllib.request
                print("server probe: HTTP",
                      urllib.request.urlopen(base, timeout=3).status)
            except Exception as e:
                print("server probe failed:", e)
            if os.environ.get("APP_AUTORECOVERED"):
                print("blank page persists after restart - giving up")
                return
            print("blank page persists - restarting the app")
            try:
                os.environ["APP_AUTORECOVERED"] = "1"
                import subprocess
                if getattr(sys, "frozen", False):
                    subprocess.Popen([sys.executable])
                else:
                    subprocess.Popen([sys.executable, os.path.abspath(__file__)])
                os._exit(0)  # release the port so the child can rebind it
            except Exception as e:
                print("auto-restart failed:", e)

        threading.Thread(target=_page_watchdog, daemon=True).start()

        webview.start(_boot)
    except ImportError:
        print(f"pywebview not available - server running at http://127.0.0.1:{port}")
        while True:
            time.sleep(3600)
    except Exception as e:
        _fatal(f"could not open the app window: {e}")


if __name__ == "__main__":
    main()
