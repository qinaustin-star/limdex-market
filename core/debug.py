"""Temporary debug logging: app.log only, gated by app.debug in config.

Lines go to stdout, which main.py redirects into dist/app.log. Nothing is
written to the service ring buffers, so the UI stays clean.

TEMPORARY: once the hiccups are gone, delete this module, BaseService.dlog,
and every dlog() call site.
"""
import time


def enabled(cfg=None):
    """True when debug output is on. Pass an already-loaded cfg when you
    have one (hot paths); otherwise the config file is read."""
    try:
        if cfg is None:
            from core import config as core_config
            cfg = core_config.ensure_ready()
        return bool((cfg.get("app", {}) or {}).get("debug", False))
    except Exception:
        return False


def dlog(tag, msg, cfg=None):
    """Print one timestamped debug line (lands in app.log). No-op when off."""
    if enabled(cfg):
        print(f"{time.strftime('%H:%M:%S')} [DEBUG][{tag}] {msg}")
