"""Limdex Market entry point.

Runs the Flask server on the FIXED port 5100 (the extension's App Export and
Discord blacklist links hardcode it), then opens the pywebview window pointing
at it.
"""
import atexit
import ctypes
import json
import logging
import os
import sys
import threading
import time

# The watchdog restarts with different arguments. Keep the guard inherited.
_OFFLINE_CHECK = __name__ == "__main__" and (
    "--offline-check" in sys.argv or os.environ.get("LIMDEX_OFFLINE_CHECK") == "1")
if _OFFLINE_CHECK:
    os.environ["LIMDEX_OFFLINE_CHECK"] = "1"
# A release test can also exercise normal warmup with the transport guard.
_LOCAL_ONLY = _OFFLINE_CHECK or (__name__ == "__main__" and os.environ.get("LIMDEX_LOOPBACK_ONLY") == "1")
if _LOCAL_ONLY:
    from core import offline_check
    offline_check.guard(lambda kind: print(f"Offline check blocked {kind}"), desktop=True)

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
        ctypes.windll.user32.MessageBoxW(0, msg, "Limdex Market - startup failed", 0x10)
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


def _enable_taskbar_min(window):
    """FormBorderStyle.None strips WS_MINIMIZEBOX/WS_SYSMENU - the taskbar
    then can't minimize the window. OR the bits back in; on a borderless
    window they draw no chrome. Runs on the GUI thread."""
    def run():
        try:
            u32 = ctypes.windll.user32
            hwnd = _hwnd(window)
            style = u32.GetWindowLongW(hwnd, -16)  # GWL_STYLE
            u32.SetWindowLongW(hwnd, -16, style | 0x80000 | 0x20000 | 0x10000)
            # SWP_FRAMECHANGED|NOMOVE|NOSIZE|NOZORDER - re-read the style
            u32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0020 | 0x0001 | 0x0002 | 0x0004)
        except Exception:
            pass
    _gui_invoke(window, run)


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


def _update_busy():
    from services.registry import registry
    return any(service.is_running() for service in tuple(registry.values()))


class WindowApi:
    """Bridge for the custom title bar (the window is frameless)."""

    def __init__(self):
        self._window = None
        self._maximized = False

    def get_update(self):
        return self._updater.status()

    def check_update(self):
        return self._updater.check()

    def start_update(self):
        return self._updater.start()

    def restart_update(self):
        return self._updater.restart()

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
    """Use the packaged icon in the notification area too."""
    from PIL import Image
    path = os.path.join(os.path.dirname(__file__), "webui", "static", "ecosystem.ico")
    with Image.open(path) as icon:
        return icon.resize((64, 64), Image.Resampling.LANCZOS)


_TRAY_SERVICES = [("poster", "Ad Poster"), ("alerts", "Trade Alerts"),
                  ("deals", "Adurite Deals"), ("dsender", "Discord Sender")]
# Services that can start from a named save: service -> (config section, key
# recording which save last populated the section). Drives the submenu radios.
_TRAY_SAVED = {"poster": ("poster", "active_save"),
               "dsender": ("discord_sender", "active_setup")}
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
            sender = cfg.get("discord_sender", {})
            if (sender.get("token") or "").strip():
                return False
            from core import discord_connect
            return not discord_connect.snapshot()["destinations"]
        if name == "poster":
            from core import poster_loops
            p = cfg.get("poster", {})
            return not p.get("player_id") or not any(poster_loops.read(p).values())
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
                          "Limdex Market")
    except Exception:
        pass


def _tray_saves(name):
    """Save names a service can be started with from the tray."""
    try:
        if name == "poster":
            from core import poster_loops
            sources = []
            for site in (None, *poster_loops.PROVIDERS):
                sources.extend((f"{site}/" if site else "") + file[:-5]
                               for file in sorted(os.listdir(poster_loops.saves_dir(site)))
                               if file.endswith(".json"))
            return sources
        if name == "dsender":
            from core import discord_client
            return [s["name"] for s in discord_client.list_setups()]
    except Exception:
        pass
    return []


def _tray_marker(name):
    """Saved sources currently loaded into the service's config."""
    try:
        from core import config as core_config
        section, key = _TRAY_SAVED[name]
        cfg = core_config.ensure_ready().get(section, {})
        legacy = cfg.get(key)
        if legacy:
            return (legacy,)
        if name == "poster":
            from core import poster_loops
            active = cfg.get("active_saves") or {}
            return tuple(f"{site}/{active[site]}" for site in poster_loops.PROVIDERS
                         if active.get(site))
    except Exception:
        pass
    return ()


def _tray_save_label(name, source):
    if name == "poster" and "/" in source:
        from core import poster_loops
        site, save = source.split("/", 1)
        return f"{poster_loops.PROVIDERS[site]} · {save}"
    return source


def _tray_apply_offline(name, source):
    """evaluate_js failed (dead renderer): write the save straight into
    config so the service still starts on it. The inventory verify and the
    UI repaint are skipped - both catch up on the next window show."""
    try:
        from core import config as core_config, discord_client, poster_loops
        if source is None:
            return "ok"
        with core_config.config_edit() as cfg:
            if name == "poster":
                site, _, save = source.rpartition("/")
                if site and site not in poster_loops.PROVIDERS:
                    return "err:unknown posting site"
                saved = poster_loops.read_save(save, site or None)
                if not any(isinstance(saved.get(key), kind)
                        for key, kind in (("trade_loops", dict), ("trades", list))):
                    return "err:save is unreadable"
                loops = poster_loops.read_saved_loops(saved, site or None)
                poster = cfg["poster"]
                if site:
                    loops = dict(poster_loops.read(poster), **{site: loops[site]})
                if not any(loops.values()):
                    return "err:the trade loops are empty"
                poster["trade_loops"] = loops
                poster.pop("trade_loop", None)
                if site:
                    poster.setdefault("active_saves", {})[site] = save
                    poster["active_save"] = ""
                else:
                    poster["active_saves"] = {}
                    poster["active_save"] = save
            elif name == "dsender":
                s = discord_client.read_setup(source)
                if not s:
                    return "err:setup not found"
                ds = cfg["discord_sender"]
                for k in ("guild_id", "guild_name", "channel_id",
                          "channel_name", "message", "attachments",
                          "min_interval", "max_interval", "auto_stop"):
                    if k in s:
                        ds[k] = s[k]
                ds["active_setup"] = source
            else:
                return "ok"
            core_config.save_config(cfg)
        return "ok"
    except Exception as e:
        return "err:" + str(e)


def _tray_run(window, name, source):
    """Apply the picked source inside the live page - the DOM stays alive
    while hidden, so the same functions the buttons call keep every field
    honest for when the window comes back. Polls window._trayResult for the
    verdict: 'ok' | 'held' | 'err:...'."""
    call = ("window._trayResult=''; trayRun(%s, %s)"
            % (json.dumps(name), json.dumps(source)))
    try:
        window.evaluate_js(call)
        for _ in range(40):
            time.sleep(0.3)
            verdict = window.evaluate_js("window._trayResult")
            if verdict:
                return str(verdict)
        return "err:the app did not answer"
    except Exception:
        return _tray_apply_offline(name, source)


def _tray_refresh_ui(window):
    """The degraded tray path skipped the page - resync pickers on show.
    Deliberately not loadCfg(): it resets in-progress editing buffers."""
    try:
        window.evaluate_js(
            "typeof refreshLoopSel==='function'&&refreshLoopSel();"
            "typeof dcRefreshSetups==='function'&&dcRefreshSetups();"
            "typeof renderLoop==='function'&&renderLoop();")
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

    def notify(text, title="Limdex Market"):
        try:
            if _tray_icon:
                _tray_icon.notify(text, title)
        except Exception:
            pass

    def pick(name, source):
        """Submenu item: apply the source (None = current setup) inside the
        page, then start - or restart when already running, so the picked
        save is what actually runs."""
        def cb(icon, item):
            verdict = _tray_run(window, name, source)
            if verdict == "held":
                notify(f"The '{name}' save needs your review - open the app",
                       f"Limdex Market - {name}")
                return
            if verdict != "ok":
                msg = verdict[4:] if verdict.startswith("err:") else verdict
                notify(f"{name}: {msg}", f"Limdex Market - {name}")
                return
            svc = registry.get(name)
            if svc is None:
                return
            if svc.is_running():
                svc.stop()
                for _ in range(40):  # stop() is a request; the run thread exits async
                    if not svc.is_running():
                        break
                    time.sleep(0.25)
            if not svc.start():
                notify(f"{name} is still stopping the previous run - try again",
                       f"Limdex Market - {name}")
        return cb

    def stop_click(name):
        def cb(icon, item):
            svc = registry.get(name)
            if svc:
                svc.stop()
        return cb

    def build_menu():
        items = [pystray.MenuItem("Show Limdex Market", show_app, default=True),
                 pystray.Menu.SEPARATOR]
        for name, label in _TRAY_SERVICES:
            if name in _TRAY_SAVED:
                sub = [pystray.MenuItem("Stop", stop_click(name),
                                        enabled=running(name)),
                       pystray.Menu.SEPARATOR,
                       pystray.MenuItem("Current setup", pick(name, None),
                                        radio=True,
                                        checked=lambda item, n=name:
                                            not _tray_marker(n))]
                sub += [pystray.MenuItem(_tray_save_label(name, s), pick(name, s), radio=name != "poster",
                                         checked=lambda item, n=name, s=s:
                                             s in _tray_marker(n))
                        for s in _tray_saves(name)]
                items.append(pystray.MenuItem(svc_label(name, label),
                                              pystray.Menu(*sub),
                                              checked=running(name)))
            else:
                items.append(pystray.MenuItem(svc_label(name, label),
                                              svc_click(name),
                                              checked=running(name)))
        items += [pystray.Menu.SEPARATOR, pystray.MenuItem("Quit", quit_app)]
        return pystray.Menu(*items)

    icon = pystray.Icon("rolimons", _tray_image(), "Limdex Market", build_menu())
    _tray_thread = threading.Thread(target=icon.run, daemon=True)
    _tray_thread.start()
    _tray_icon = icon
    threading.Thread(target=_tray_menu_watchdog, args=(icon, build_menu),
                     daemon=True).start()
    return icon


def _tray_menu_watchdog(icon, build_menu):
    """Rebuild the menu when service run-states or save lists change. pystray
    only rebuilds after its own clicks, so checkmarks and the save radios go
    stale when things change from the web UI. Rebuild only on state CHANGE -
    an unconditional rebuild can destroy a menu the user currently has open."""
    last = None
    while True:
        try:
            from services.registry import registry
            states = []
            for n, _ in _TRAY_SERVICES:
                entry = [bool(registry.get(n) and registry.get(n).is_running()),
                         _svc_needs_setup(n)]
                if n in _TRAY_SAVED:
                    entry += [tuple(_tray_saves(n)), _tray_marker(n)]
                states.append(tuple(entry))
            states = tuple(states)
            if states != last and _tray_thread.is_alive():
                icon.menu = build_menu()
                icon.update_menu()
            last = states
        except Exception:
            pass
        time.sleep(1)


def _remember_running_services():
    from core import config as core_config
    from services.registry import registry

    try:
        running = [name for name, _ in _TRAY_SERVICES
                   if name in registry and registry[name].status()["phase"] == "running"]
        with core_config.config_edit() as cfg:
            if cfg["app"].get("resume_services", []) != running:
                cfg["app"]["resume_services"] = running
                core_config.save_config(cfg)
    except Exception as e:
        print(f"Could not save service states: {e}")


def main():
    global _single_instance_handle
    from core.single_instance import acquire
    recovery = "--recovery-wait" in sys.argv
    try:
        _single_instance_handle = acquire(
            r"Local\UnifiedApps.Rolimons", wait_seconds=15 if recovery else 0)
    except Exception as e:
        print(f"could not establish single-instance guard: {e}")
        return
    if _single_instance_handle is None:
        message = "Limdex Market is already running. Check the taskbar and notification area."
        try:
            ctypes.windll.user32.MessageBoxW(0, message, "Limdex Market", 0x40)
        except Exception:
            print(message)
        return
    _redirect_output_to_log()
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    from core import config as core_config
    try:
        cfg = core_config.ensure_ready()
    except core_config.ConfigError as exc:
        _fatal(str(exc))
    except Exception:
        _fatal("Cannot open local settings. Check folder permissions and close any files in use.")
    previous = cfg["app"].get("resume_services", [])
    resume_services = [name for name, _ in _TRAY_SERVICES if name in previous] if isinstance(previous, list) else []
    port = 5100
    print(f"Limdex Market on port {port} "
          f"(debug={'ON' if cfg.get('app', {}).get('debug') else 'off'})")
    app = create_app(resume_services=() if _OFFLINE_CHECK else resume_services)
    if _LOCAL_ONLY:
        offline_check.local_content(app)
    try:
        # bind in the MAIN thread: a probe-then-bind race (or a second
        # instance grabbing the port) raises here, before the window opens —
        # not as a silent traceback in a dead daemon thread
        from werkzeug.serving import make_server
        server = make_server("127.0.0.1", port, app, threaded=True)
    except (Exception, SystemExit):
        _fatal(f"Cannot open local port {port}. Check whether another app is using it and retry.")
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
    if not _OFFLINE_CHECK:
        threading.Thread(target=_warm_imports, daemon=True).start()

    try:
        import webview
        api = WindowApi()
        window = webview.create_window("Limdex Market", f"http://127.0.0.1:{port}",
                                       width=1280, height=860, resizable=True,
                                       frameless=True, easy_drag=False, min_size=(960, 600),
                                       shadow=False, background_color="#1a1a1c", js_api=api)
        api._window = window
        from core.updates import Updater
        api._updater = Updater(_update_busy, window, port,
                               enabled=bool(getattr(sys, "frozen", False)) and not _LOCAL_ONLY)
        window.events.closed += api._updater.close
        api._updater.open()
        if not _OFFLINE_CHECK:
            window.events.closing += _remember_running_services
        window.events.closed += _stop_tray
        # Degraded tray picks skip the page, so resync selectors on show.
        window.events.shown += lambda: _tray_refresh_ui(window) if _tray_icon else None
        atexit.register(_stop_tray)
        window.events.shown += lambda: _round_corners(window)
        window.events.maximized += lambda: _round_corners(window)
        window.events.restored += lambda: _round_corners(window)
        window.events.resized += lambda: _round_corners_soon(window)

        def _boot():
            if not _wait_for_native(window):
                return
            _enable_taskbar_min(window)
            _round_corners(window)
            if not window.events.closed.is_set():
                _start_tray(window)
                if window.events.closed.is_set():
                    _stop_tray()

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
                    subprocess.Popen([sys.executable, "--recovery-wait"])
                else:
                    subprocess.Popen([sys.executable, os.path.abspath(__file__),
                                      "--recovery-wait"])
                os._exit(0)  # release the port so the child can rebind it
            except Exception as e:
                print("auto-restart failed:", e)

        threading.Thread(target=_page_watchdog, daemon=True).start()

        if _LOCAL_ONLY:
            import tempfile
            with tempfile.TemporaryDirectory(prefix="limdex-webview-", ignore_cleanup_errors=True) as profile:
                webview.start(_boot, gui="edgechromium", private_mode=True, storage_path=profile)
        else:
            webview.start(_boot)
    except ImportError:
        _fatal("Cannot load the desktop window. Check WebView2 and the Visual C++ runtime, then reinstall.")
    except Exception:
        _fatal("Cannot open the desktop window. Check WebView2 and the Visual C++ runtime.")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
