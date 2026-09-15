"""Temporary debug logging: app.log only, gated by app.debug in config.

Lines go to stdout, which main.py redirects into dist/app.log. Nothing is
written to the service ring buffers, so the UI stays clean.

TEMPORARY: once the hiccups are gone, delete this module, BaseService.dlog,
and every dlog() call site.
"""
import re
import time

# Discord webhook URLs (requests exceptions embed the full URL in their
# message), JWTs, and long opaque tokens: none of these belong in app.log.
_WEBHOOK_RE = re.compile(
    r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\S+", re.I)
_OPAQUE_RE = re.compile(r"\b[A-Za-z0-9_\-\.]{40,}\b")


def scrub(text):
    """Redact secret-shaped strings from anything about to be logged."""
    text = _WEBHOOK_RE.sub("<webhook>", str(text))
    return _OPAQUE_RE.sub("<redacted>", text)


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
        print(f"{time.strftime('%H:%M:%S')} [DEBUG][{tag}] {scrub(msg)}")
