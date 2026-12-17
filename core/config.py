r"""Rolimons App configuration: schema, one-shot seed import, loading.

The one-shot seed (first run only, when data\config.json is absent) parses
the ORIGINAL sibling scripts READ-ONLY to pull in their hard-coded values:
  ..\Trade Ad Poster\Trade Ad Poster.py      (CONFIG dict)
  ..\Adurite Alerter\Alerter.py              (module constants)
  ..\Rolimons Trade Alerter\rolimon_bot.py   (__main__ constants)
  ..\Rolimons Trade Alerter\my_inventory.txt / wanted_items.txt
Originals are never mutated. When the sources are absent (frozen exe moved
away from them, or already seeded) defaults are written instead.
"""
import contextlib
import json
import os
import re
import sys
import threading

from adurite_api import MAX_RATE, bounded_rate
from core import state

_SCHEMA_VERSION = 1

# Guards read-modify-write of the config file. See config_edit().
_EDIT_LOCK = threading.RLock()

_DEFAULTS = {
    "poster": {
        "rolimons_enabled": True,
        "routility_enabled": True,
        "player_id": None,
        "roli_verification": "",
        "routility_manual_session": "",
        "roblox_cookie": "",
        "delay_minutes": 24,
        "use_webhook": True,
        "webhook_url": "",
        "channel_id": "",
        "exclude_hold": True,
        "trade_loop": [],
        "active_save": "",
    },
    "trade_alerts": {
        "rolimons_enabled": True,
        "routility_enabled": True,
        "webhook_url": "",
        "channel_id": "",
        "discord_user_id": "",
        "avoid_projected_offers": True,
        "require_all_requested": False,
        "request_alternatives_enabled": False,
        "request_alternatives_tolerance_pct": 10.0,
        "include_requesting_adds": True,
        "max_side_ratio": 150,
        "hold_scope": "off",
        "inventory_txt": "",
        "wanted_txt": "",
        "inventory_ids": [],
        "wanted_ids": [],
        "value_filters": {},
        "value_filters_by_basis": {},
        "alert_value_basis": "rolimons_value",
        "display_value_basis": "rolimons_value",
        "usd_per_1000_robux": "",
    },
    "adurite": {
        "webhook_url": "",
        "channel_id": "",
        "discord_user_id": "",
        "min_value": 20000,
        "max_value": 100000,
        "max_rate": MAX_RATE,
        "poll_interval": 2,
        "snipe_mode": True,
        "helper_auto": True,
        "public_uaid_only": False,
        "snipe_item_ids": [],
        "ext_loaded_ids": [],
        "blacklist_ids": [],
        "pending_app_export": {"ids": [], "saved_at": None},
        "payment_toggles": {"stripe": True, "paypal": True, "card": True,
                            "applepay": True, "aduritepay": True},
        "cookies": {},
    },
    "discord_sender": {
        "token": "",
        "guild_id": None,
        "guild_name": "",
        "channel_id": None,
        "channel_name": "",
        "message": "",
        "attachments": [],
        "min_interval": 25,
        "max_interval": 25,
        "auto_stop": None,
        "profiles": [],
        "active_setup": "",
    },
    "app": {"seeded": False, "webhook_url": "", "discord_user_id": "",
            "bot_token": "",
            "debug": False, "ui_mode": False},
}


def ua_root():
    """App root (exe dir when frozen, source root otherwise)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def data_dir():
    return state.data_dir()


def config_path():
    return os.path.join(state.data_dir(), "config.json")


def _deep_merge(base, extra):
    out = dict(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _read(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _eco_root():
    """The Rolimons Ecosystem folder (parent of the app dir) when present."""
    parent = os.path.dirname(ua_root())
    return parent if os.path.isdir(parent) else None


def _script_path(*parts):
    root = _eco_root()
    if not root:
        return None
    p = os.path.join(root, *parts)
    return p if os.path.isfile(p) else None


def _rx(pattern, text, flags=0):
    m = re.search(pattern, text, flags)
    return m.group(1) if m else None


def _bool_like(v):
    if v is None:
        return None
    return str(v).strip().lower() in ("true", "1")


def seed_from_originals():
    """Parse the original scripts (READ-ONLY) -> config dict or None.

    Returns a partially-filled dict; missing pieces keep defaults.
    """
    poster_src_path = _script_path("Trade Ad Poster", "Trade Ad Poster.py")
    alerter_src_path = _script_path("Adurite Alerter", "Alerter.py")
    bot_src_path = _script_path("Rolimons Trade Alerter", "rolimon_bot.py")
    if not any((poster_src_path, alerter_src_path, bot_src_path)):
        return None
    try:
        poster = _read(poster_src_path) if poster_src_path else ""
        alerter = _read(alerter_src_path) if alerter_src_path else ""
        bot = _read(bot_src_path) if bot_src_path else ""
    except OSError:
        return None

    cfg = {}
    if poster:
        p = {}
        pid = _rx(r"'player_id'\s*:\s*(\d+)", poster)
        if pid:
            p["player_id"] = int(pid)
        roli = _rx(r"'roli_verification'\s*:\s*'([^']+)'", poster)
        if roli:
            p["roli_verification"] = roli
        delay = _rx(r"'delay_minutes'\s*:\s*(\d+)", poster)
        if delay:
            p["delay_minutes"] = int(delay)
        wh = _rx(r"'webhook_url'\s*:\s*'(https://discord\.com/api/webhooks/[^']+)'", poster)
        if wh:
            p["webhook_url"] = wh
        cfg["poster"] = p

    if alerter:
        a = {}
        wh = _rx(r'DISCORD_WEBHOOK_URL\s*=\s*"(https://discord\.com/api/webhooks/[^"]+)"',
                 alerter)
        if wh:
            a["webhook_url"] = wh
        for key in ("MIN_VALUE", "MAX_VALUE", "MAX_RATE", "POLL_INTERVAL"):
            v = _rx(rf"{key}\s*=\s*([\d.]+|None)", alerter)
            if v is not None:
                a[key.lower()] = None if v == "None" else float(v) if "." in v else int(v)
        snipe = _rx(r"SNIPE_MODE\s*=\s*(True|False)", alerter)
        if snipe is not None:
            a["snipe_mode"] = snipe == "True"
        raw = _rx(r'SNIPE_ITEM_IDS_RAW\s*=\s*"([^"]+)"', alerter, re.DOTALL)
        if raw:
            a["snipe_item_ids"] = [s.strip() for s in raw.replace("\n", ",").split(",")
                                   if s.strip()]
        cookies = _rx(r"ADURITE_COOKIES\s*=\s*\{(.*?)^\}", alerter,
                      re.DOTALL | re.MULTILINE)
        if cookies:
            jar = {}
            for k, v in re.findall(r"""["']([^"']+)["']\s*:\s*["']([^"']*)["']""",
                                   cookies):
                jar[k] = v
            a["cookies"] = jar
        cfg["adurite"] = a

    if bot:
        t = {}
        wh = _rx(r'DISCORD_WEBHOOK_URL\s*=\s*"(https://discord\.com/api/webhooks/[^"]+)"',
                 bot)
        if wh:
            t["webhook_url"] = wh
        uid = _rx(r'DISCORD_USER_ID\s*=\s*"(\d+)"', bot)
        if uid:
            t["discord_user_id"] = uid
        mp = _rx(r"MIN_PROFIT_PERCENT\s*=\s*(-?\d+)", bot)
        if mp is not None:
            t["min_profit_percent"] = int(mp)
        ap = _rx(r"AVOID_PROJECTED_OFFERS\s*=\s*(True|False)", bot)
        if ap is not None:
            t["avoid_projected_offers"] = ap == "True"
        ra = _rx(r"REQUIRE_ALL_REQUESTED_ITEMS\s*=\s*(True|False)", bot)
        if ra is not None:
            t["require_all_requested"] = ra == "True"
        inv_path = _script_path("Rolimons Trade Alerter", "my_inventory.txt")
        wanted_path = _script_path("Rolimons Trade Alerter", "wanted_items.txt")
        try:
            if inv_path:
                t["inventory_txt"] = _read(inv_path)
            if wanted_path:
                t["wanted_txt"] = _read(wanted_path)
        except OSError:
            pass
        cfg["trade_alerts"] = t
    return cfg


@contextlib.contextmanager
def config_edit():
    """Read, change and write back the config as one indivisible unit.

    A change is two separate calls: read the file, then write the whole file
    back. So two requests that each save a different setting can both read
    the same starting file, each change only their own part of it, and both
    then write it back. Whichever finishes last silently erases the other's
    change. Nothing reports an error - a setting just stops being saved, and
    the cause is invisible from the request that lost.

    Not theoretical: saving a setting and adding a Discord blacklist item in
    the same moment is enough, because the app is a threaded HTTP server.

    A lock inside save_config() would not help - by then the edit is already
    lost. The lock has to be held from the read through to the write, so the
    whole read-modify-write runs here:

        with core_config.config_edit() as cfg:
            cfg["poster"]["ad_delay"] = 45
            core_config.save_config(cfg)

    Re-entrant, because work inside the block may call back into here.
    """
    with _EDIT_LOCK:
        yield ensure_ready()


def ensure_ready(force=False):
    """Create data\\config.json on first run (seeding originals); return cfg.

    Existing files are deep-merged over defaults so NEW default keys appear
    on old installs (missing keys filled in, saved values never clobbered).
    Corrupt existing JSON raises ConfigError without writing anything.
    """
    state.migrate_from_source()
    path = config_path()
    if os.path.isfile(path) and not force:
        try:
            loaded = _read_json(path)
        except (ValueError, OSError) as exc:
            raise ConfigError("Cannot read data/config.json. Keep a copy and restore a valid backup.") from exc
        return _upgrade_loaded(loaded)

    cfg = json.loads(json.dumps(_DEFAULTS))
    warnings = []
    if not cfg["app"].get("seeded"):
        seeded = seed_from_originals()
        if seeded:
            for section, values in seeded.items():
                cfg[section] = _deep_merge(cfg[section], values)
            warnings.append("seeded settings from the original scripts")
        else:
            warnings.append("original scripts not found - defaults written")
        cfg["app"]["seeded"] = True
    # Same upgrade pass as the on-disk path: script-seeded values (a legacy
    # user id, say) feed the same defaults a resave would produce.
    cfg = _upgrade_loaded(cfg)
    tmp = _unique_tmp(path)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, path)  # atomic: no partial writes
    for w in warnings:
        print(f"[config] {w}")
    return cfg


def _unique_tmp(path):
    """Per-process temp path. Two overlapping saves (Flask threads, rapid
    autosaves) must never share one tmp file: same-name tmps let one thread
    truncate the other's half-written file and publish corruption."""
    import threading
    return f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"


def _read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _normalize_adurite_rate(cfg):
    """Apply the ceiling to older settings and internal saves without rounding."""
    adurite = cfg.get("adurite")
    if isinstance(adurite, dict) and "max_rate" in adurite:
        cfg["adurite"] = dict(adurite, max_rate=bounded_rate(adurite["max_rate"]))


def _upgrade_loaded(cfg):
    if not isinstance(cfg, dict) or any(
            key in cfg and not isinstance(cfg[key], dict) for key in _DEFAULTS):
        raise ConfigError("Invalid settings in data/config.json. Keep a copy and restore a valid backup.")
    out = _deep_merge(_DEFAULTS, cfg)
    # _deep_merge shallow-copies the outer dict: nested sections still alias
    # _DEFAULTS, so every section touched below is replaced with its own dict
    # BEFORE writing - the defaults must never take on a user's values.
    _normalize_adurite_rate(out)
    poster = dict(out.get("poster") or {})
    poster.setdefault("routility_delay_minutes", poster.get("delay_minutes", 24))
    out["poster"] = poster
    app = dict(out.get("app") or {})
    out["app"] = app
    # No webhook->app migration: per-service webhook_url is the real setting.
    if not app.get("discord_user_id"):
        for sec in ("trade_alerts", "adurite"):
            uid = out.get(sec, {}).get("discord_user_id") or ""
            if uid:
                app["discord_user_id"] = uid
                break
    # A section user id that merely duplicates the shared one is a leftover
    # copy, not a user override - drop it so the shared value rules.
    for sec in ("poster", "trade_alerts", "adurite"):
        s = out.get(sec)
        if (isinstance(s, dict) and s.get("discord_user_id")
                and s["discord_user_id"] == app.get("discord_user_id")):
            s = dict(s)
            s.pop("discord_user_id")
            out[sec] = s
    # Ping toggles: existing users had an unconditional ping, so seed both ON
    # when a mention id already exists; brand-new installs start silent.
    for k in ("ping_wanted", "ping_generic"):
        if k not in app:
            app[k] = bool(app.get("discord_user_id"))
    # Per-service channels replaced the shared bot channel: seed each empty
    # service channel from the old shared value once, then drop the key.
    legacy_chan = app.get("bot_channel_id") or ""
    if legacy_chan:
        for sec in ("trade_alerts", "adurite", "poster"):
            s = out.get(sec)
            if isinstance(s, dict) and not s.get("channel_id"):
                out[sec] = dict(s, channel_id=legacy_chan)
    app.pop("bot_channel_id", None)
    alerts = dict(out.get("trade_alerts") or {})
    alerts.pop("min_profit_percent", None)
    alerts.setdefault("max_side_ratio_enabled", bool(alerts.get("max_side_ratio")))
    if not alerts.get("max_side_ratio"):
        alerts["max_side_ratio"] = 150
    out["trade_alerts"] = alerts
    return out


def shared_webhook(cfg, section):
    """Effective webhook: the service's own URL wins, else the shared app one."""
    if not isinstance(cfg, dict):
        return ""
    return (cfg.get(section, {}).get("webhook_url") or ""
            or cfg.get("app", {}).get("webhook_url") or "")


def shared_mention(cfg, section):
    """Effective @mention user id: the service's own, else the shared app one."""
    if not isinstance(cfg, dict):
        return ""
    return (cfg.get(section, {}).get("discord_user_id") or ""
            or cfg.get("app", {}).get("discord_user_id") or "")


def save_config(cfg):
    """Persist edits back to data\\config.json atomically.

    Retries transient Windows file locks (AV/indexer vs rapid autosaves).

    Fine on its own for a whole-file write, but if this cfg was read by
    ensure_ready() and then changed, use config_edit() instead - see the
    lost-update note there. The lock taken here is re-entrant and only stops
    two saves from interleaving part-way through a write.
    """
    import time
    cfg["schema_version"] = _SCHEMA_VERSION
    _normalize_adurite_rate(cfg)
    path = config_path()
    payload = json.dumps(cfg, indent=2)
    with _EDIT_LOCK:
        for attempt in range(5):
            try:
                tmp = _unique_tmp(path)
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(payload)
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.3)


class ConfigError(Exception):
    pass
