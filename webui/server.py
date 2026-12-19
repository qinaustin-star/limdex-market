"""WebUI server for the Rolimons App - Flask routes behind the pywebview window.

Tabs: Ad Poster | Trade Alerts | Adurite Deals | Settings.
Service threads register themselves in services.registry by name
("poster" | "alerts" | "deals"); start/stop/status/log routes are generic.
"""
import hashlib
import json
import math
import os
import re
import time
import traceback
from threading import Lock
from uuid import uuid4

from flask import Flask, g, jsonify, request, render_template, send_file, got_request_exception

from adurite_api import MAX_RATE
from core import config as core_config
from core import ad_valuation, imgcache, poster_loops, routility_ads
from core import extensions, state


MASK = "\u2022" * 8
MANUAL_ROUTILITY_SESSION = "routility_manual_session"
# section -> keys never sent to the UI in the clear. "cookies" is a dict of
# name -> value; every value inside it is masked.
SECRET_KEYS = {
    "poster": ("roblox_cookie", "roli_verification", "webhook_url", MANUAL_ROUTILITY_SESSION),
    "trade_alerts": ("webhook_url",),
    "adurite": ("webhook_url", "cookies"),
    "discord_sender": ("token",),
    "app": ("webhook_url", "bot_token"),
}


def _masked_config(cfg, *, full=False):
    """Copy of cfg with secret values replaced by MASK (empty stays empty)."""
    out = dict(cfg)
    masked_keys = {"poster": (MANUAL_ROUTILITY_SESSION,)} if full else SECRET_KEYS
    for section, keys in masked_keys.items():
        values = cfg.get(section)
        if not isinstance(values, dict):
            continue
        clone = dict(values)
        for key in keys:
            current = clone.get(key)
            if isinstance(current, dict):
                clone[key] = {k: (MASK if v else v) for k, v in current.items()}
            elif current:
                clone[key] = MASK
        out[section] = clone
    return out


def _is_masked(value):
    """True when the UI echoed a masked value back instead of a real one."""
    if isinstance(value, str):
        return value == MASK or (bool(value) and set(value) == {"\u2022"})
    if isinstance(value, dict):
        return bool(value) and all(_is_masked(v) for v in value.values())
    return False


def _keep_secret(section, key, value):
    """True when an incoming value must NOT overwrite what is stored: blank or
    a mask echo. Prevents a settings save from wiping a cookie or token.
    Explicit JSON null clears webhook URLs and the manual RoUtility session.
    Other secrets keep blank-means-unchanged."""
    if key not in SECRET_KEYS.get(section, ()):
        return False
    if value is None:
        return key not in ("webhook_url", MANUAL_ROUTILITY_SESSION)
    if isinstance(value, str) and not value.strip():
        return True
    # empty dict = the cookie jar field was blank; keep what is stored
    if isinstance(value, dict) and not value:
        return True
    return _is_masked(value)


_CALLBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")
_MUTATING_METHODS = ("POST", "PUT", "PATCH", "DELETE")


def _host_only(host):
    """Bare hostname out of a Host header / netloc value (drops any :port)."""
    host = (host or "").strip().lower()
    if host.startswith("["):                 # [::1]:5100
        return host.split("]")[0] + "]"
    return host.split(":")[0]


def _host_allowed(host):
    """This is a localhost service: a foreign Host means either a DNS
    rebinding attempt or a direct hit from elsewhere."""
    return _host_only(host) in _CALLBACK_HOSTS


def _same_origin_write():
    """Loopback services on other ports do not own this app's settings."""
    return (request.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"
            and request.headers.get("Origin", request.host_url[:-1]) == request.host_url[:-1])


def _loop_currency_error(trades):
    if not ad_valuation.valid_loop_cash(trades):
        return "USD amounts must be nonnegative with at most two decimal places."
    if any(isinstance(trade, dict) and
           not routility_ads.valid_robux_amount(trade.get("request_robux", 0))
           for trade in trades):
        return "Requested Robux must be a whole number from 0 to 1,000,000,000."
    return None


def _poster_loops_error(loops):
    if not isinstance(loops, dict) or loops.keys() != poster_loops.PROVIDERS.keys():
        return "Provide both the Rolimons and RoUtility trade lists."
    for trades in loops.values():
        if not isinstance(trades, list) or any(not isinstance(trade, dict) for trade in trades):
            return "Each posting loop must be a list of trades."
        if error := _loop_currency_error(trades):
            return error
    if any(routility_ads.requires_routility(trade) for trade in loops["rolimons"]):
        return "The Rolimons loop contains a RoUtility-only ad."
    return None


def create_app(*, resume_services=()):
    app = Flask(__name__)
    from webui import discord_connections
    discord_connections.register(app)
    resume = {"services": list(resume_services), "id": uuid4().hex} if resume_services else None

    @app.before_request
    def _action_timer():
        g.action_started = time.perf_counter()

    @app.after_request
    def _action_log(response):
        from core.debug import dlog, event
        elapsed = (time.perf_counter() - getattr(g, "action_started", time.perf_counter())) * 1000
        message = f"{request.method} {request.path} -> {response.status_code} ({elapsed:.0f}ms)"
        if request.path != "/api/ui/event" and request.endpoint != "extension_presence":
            if request.method in ("POST", "PUT", "PATCH", "DELETE") or response.status_code >= 400:
                event("api", message)
            else:
                dlog("api", message)
        return response

    def _unhandled_error(sender, exception, **extra):
        from core.debug import event
        event("error", f"{request.method} {request.path}: {type(exception).__name__}: {exception}\n" +
              "".join(traceback.format_exception(type(exception), exception, exception.__traceback__)))

    got_request_exception.connect(_unhandled_error, sender=app, weak=False)

    @app.post("/api/ui/event")
    def ui_event():
        from core.debug import dlog, event
        data = request.get_json(silent=True) or {}
        action = str(data.get("action", ""))[:30]
        control = str(data.get("control", ""))[:120]
        if action == "error":
            event("ui", str(data.get("message", "UI error"))[:2000])
        else:
            dlog("ui", f"{action} {control}")
        return jsonify({"ok": True})
    # one request may carry a message plus attachments; Discord's own cap is
    # 25 MB, so refuse anything larger before the handler ever sees it
    app.config["MAX_CONTENT_LENGTH"] = 26 * 1024 * 1024

    import services  # registers service singletons into the registry
    services.register_all()

    @app.before_request
    def _local_only():
        """Reject foreign hosts (DNS rebinding) and cross-site writes (CSRF).
        The UI and the Discord blacklist link are both same-origin, so nothing
        legitimate is affected; a visited web page can no longer drive the app."""
        if not _host_allowed(request.host):
            return jsonify({"error": "forbidden host"}), 403
        # Only this one write-only hint accepts a Chrome extension origin.
        # The handler validates the exact request before updating memory.
        if request.endpoint == "extension_presence" and request.method == "POST":
            return None
        if request.method in _MUTATING_METHODS and not _same_origin_write():
            return jsonify({"error": "cross-site request blocked"}), 403
        return None

    @app.get("/")
    def index():
        return render_template("index.html", resume=resume)

    @app.post("/api/extensions/presence/<name>")
    def extension_presence(name):
        origin = request.headers.get("Origin", "")
        marker = b"limdex-presence-v1"
        if (name not in extensions.NAMES or request.host != "127.0.0.1:5100"
                or request.remote_addr != "127.0.0.1" or request.query_string
                or not re.fullmatch(r"chrome-extension://[a-p]{32}", origin)
                or request.headers.get("Sec-Fetch-Mode") != "cors"
                or request.headers.get("Cookie") or request.headers.get("Authorization")
                or request.mimetype != "text/plain" or request.content_length != len(marker)
                or request.get_data(cache=False) != marker):
            return "", 403
        extensions.announce(name)
        return "", 204, {"Access-Control-Allow-Origin": origin, "Cache-Control": "no-store",
                         "Vary": "Origin"}

    @app.get("/api/extensions")
    def extension_status():
        if request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return "", 403
        staged = core_config.ensure_ready().get("adurite", {}).get("pending_app_export")
        status = {name: extensions.connected(name) for name in extensions.NAMES}
        status["staged"] = isinstance(staged, dict) and bool(staged.get("ids") or staged.get("filters"))
        # Refresh the preview on a new export, even if it has the same count
        # and second-resolution timestamp. Never export other settings here.
        revision = request.headers.get("X-Catalog-Preview")
        if revision is not None and status["staged"]:
            preview = {k: staged[k] for k in ("ids", "saved_at", "filters") if k in staged}
            data = json.dumps(preview, sort_keys=True).encode()
            status["revision"] = hashlib.sha256(data).hexdigest()
            if revision != status["revision"]:
                status["preview"] = preview
        return jsonify(status), 200, {"Cache-Control": "no-store"}

    # ---- config ----
    @app.get("/api/config")
    def get_config():
        cfg = core_config.ensure_ready()
        alerts = cfg.get("trade_alerts", {})
        if (ranges := ad_valuation.item_filters(alerts)) is not None:
            cfg = dict(cfg, trade_alerts=dict(alerts, item_value_filters=ranges))
        return jsonify(_masked_config(cfg, full=request.args.get("full") == "1"))

    @app.get("/api/config/path")
    def get_config_path():
        return jsonify({"path": core_config.config_path()})

    @app.post("/api/config")
    def post_config():
        # no force=True: only real JSON posts are parsed, so a cross-site
        # text/plain POST can no longer smuggle a config write past CORS
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict) or not body:
            return jsonify({"error": "body must be a JSON object"}), 400
        adurite = body.get("adurite")
        if "adurite" in body and not isinstance(adurite, dict):
            return jsonify({"error": "Adurite settings must be a JSON object"}), 400
        previous_ids = None
        if isinstance(adurite, dict):
            if "blacklist_previous" in adurite:
                previous_ids = adurite.pop("blacklist_previous")
                for ids in (previous_ids, adurite.get("blacklist_ids")):
                    if not isinstance(ids, list) or any(type(i) is not int or not 0 < i < 2**53 for i in ids):
                        return jsonify({"error": "Invalid blacklist item ID."}), 400
            if "max_rate" in adurite:
                rate = adurite["max_rate"]
                if type(rate) not in (int, float) or not 0 < rate <= MAX_RATE:
                    return jsonify({"error": f"Enter a rate above $0 and up to ${MAX_RATE:g} per 1,000 value."}), 400
            for key in ("helper_auto", "public_uaid_only"):
                if key in adurite and not isinstance(adurite[key], bool):
                    return jsonify({"error": f"{key} must be boolean"}), 400
        preferences = body.get("app")
        if isinstance(preferences, dict):
            if ("last_tab" in preferences and
                    preferences["last_tab"] not in ("poster", "alerts", "deals", "dsender")):
                return jsonify({"error": "Unknown workspace tab"}), 400
            if ("last_poster_provider" in preferences and
                    preferences["last_poster_provider"] not in tuple(poster_loops.PROVIDERS)):
                return jsonify({"error": "Unknown workspace posting site"}), 400
            if "last_discord_setup" in preferences:
                name = preferences["last_discord_setup"]
                if not isinstance(name, str) or (name and not re.fullmatch(r"[\w -]{1,60}", name)):
                    return jsonify({"error": "Invalid workspace setup name"}), 400
        poster = body.get("poster")
        if isinstance(poster, dict):
            for key in ("delay_minutes", "routility_delay_minutes"):
                if key in poster:
                    delay = poster[key]
                    if type(delay) is not int or not 15 <= delay < 2**53:
                        return jsonify({"error": "Ad Delay must be a whole number of at least 15 minutes."}), 400
        if isinstance(poster, dict) and "trade_loops" in poster:
            if error := _poster_loops_error(poster["trade_loops"]):
                return jsonify({"error": error}), 400
        if isinstance(poster, dict) and isinstance(poster.get("trade_loop"), list):
            if error := _loop_currency_error(poster["trade_loop"]):
                return jsonify({"error": error}), 400
        if isinstance(poster, dict) and MANUAL_ROUTILITY_SESSION in poster:
            value = poster[MANUAL_ROUTILITY_SESSION]
            try:
                if value is not None and not isinstance(value, str):
                    raise ValueError
                if not _keep_secret("poster", MANUAL_ROUTILITY_SESSION, value):
                    jar = routility_ads.parse_session_header(value) if value is not None else {}
                    poster[MANUAL_ROUTILITY_SESSION] = (
                        ";".join(f"{name}={cookie}" for name, cookie in jar.items()) if jar else None
                    )
            except ValueError:
                return jsonify({"error": "Paste RoUtility cookies as name=value pairs separated by semicolons."}), 400
        alerts = body.get("trade_alerts")
        if isinstance(alerts, dict):
            if "item_value_filters" in alerts:
                item_filters = alerts["item_value_filters"]
                if not isinstance(item_filters, dict) or any(
                    not re.fullmatch(r"[1-9][0-9]{0,19}", item)
                    or not isinstance(bounds, dict)
                    or bounds.get("basis") not in tuple(ad_valuation.BASIS_LABELS)
                    or any(bounds.get(key) is not None and ad_valuation.amount(bounds[key]) is None
                           for key in ("min", "max"))
                    for item, bounds in item_filters.items()
                ):
                    return jsonify({"error": "Invalid item valuation filters"}), 400
            for key in ("alert_value_basis", "display_value_basis"):
                if key in alerts and alerts[key] not in tuple(ad_valuation.BASIS_LABELS):
                    return jsonify({"error": "Unknown valuation source"}), 400
            if "usd_per_1000_robux" in alerts and alerts["usd_per_1000_robux"] != "":
                if not ad_valuation.amount(alerts["usd_per_1000_robux"]):
                    return jsonify({"error": "Enter a positive USD rate per 1,000 Robux, or clear the rate."}), 400
            ranges = alerts.pop("value_filters_by_basis", None)
            if ranges is not None and (not isinstance(ranges, dict) or any(
                basis not in ("routility_value", ad_valuation.USD_BASIS) or not isinstance(filters, dict)
                for basis, filters in ranges.items()
            )):
                return jsonify({"error": "Invalid provider ranges"}), 400
        else:
            ranges = None
        if isinstance(alerts, dict):
            if 'request_alternatives_enabled' in alerts and type(alerts['request_alternatives_enabled']) is not bool:
                return jsonify({'error': 'request_alternatives_enabled must be boolean'}), 400
            if 'request_alternatives_tolerance_pct' in alerts:
                tolerance = alerts['request_alternatives_tolerance_pct']
                try:
                    valid = type(tolerance) in (int, float) and math.isfinite(tolerance) and tolerance >= 0
                except OverflowError:
                    valid = False
                if not valid:
                    return jsonify({'error': 'request_alternatives_tolerance_pct must be a finite nonnegative number'}), 400
        if isinstance(alerts, dict) and "hold_scope" in alerts and alerts["hold_scope"] not in ("off", "all", "watched"):
            return jsonify({"error": "hold_scope must be off, all, or watched"}), 400
        if isinstance(alerts, dict) and "max_side_ratio_enabled" in alerts and not isinstance(alerts["max_side_ratio_enabled"], bool):
            return jsonify({"error": "max_side_ratio_enabled must be boolean"}), 400
        # One read-modify-write, held as a unit: saving settings while
        # something else writes another section would otherwise drop one of
        # them without any error. See core.config.config_edit.
        with core_config.config_edit() as cfg:
            if previous_ids is not None:
                # An alert link can add a blacklist entry while Settings is open.
                # Apply only this editor's changes to the latest saved list.
                before = set(previous_ids)
                edited = adurite["blacklist_ids"]
                removed = before.difference(edited)
                current = cfg.get("adurite", {}).get("blacklist_ids") or []
                merged = dict.fromkeys(int(i) for i in current
                                       if str(i).isascii() and str(i).isdigit() and len(str(i)) <= 16
                                       and 0 < int(i) < 2**53 and int(i) not in removed)
                merged.update(dict.fromkeys(i for i in edited if i not in before))
                adurite["blacklist_ids"] = list(merged)
            if isinstance(poster, dict) and isinstance(poster.get("trade_loop"), list) and "trade_loops" not in poster:
                cfg["poster"].pop("trade_loops", None)
            for section, values in body.items():
                if section in ("schema_version",):
                    continue
                if section not in cfg or not isinstance(values, dict):
                    continue
                cfg[section].update({k: v for k, v in values.items()
                                     if not _keep_secret(section, k, v)})
            if ranges:
                previous = cfg["trade_alerts"].get("value_filters_by_basis")
                cfg["trade_alerts"]["value_filters_by_basis"] = {
                    **(previous if isinstance(previous, dict) else {}), **ranges}
            core_config.save_config(cfg)
        from core import debug as _debug
        _debug.dlog("server", f"config saved: sections={sorted(body.keys())}")
        if previous_ids is not None:
            return jsonify(ok=True, blacklist_ids=adurite["blacklist_ids"])
        return jsonify({"ok": True})

    # ---- inventory + catalog (trade-alert list pickers) ----
    def _ensure_migrated():
        """One-time txt -> id migration; returns {id_key: (matched, missed)}.
        Only blanks a txt key that was actually migrated. A paste made while
        id lists already exist is left in place and reported as pending_txt
        instead of being silently discarded."""
        from core import catalog as _catalog
        # Reads its own config inside the lock rather than being handed one.
        # Taking cfg as an argument split the read and the write across a
        # function boundary, which is exactly the window where a concurrent
        # save gets lost.
        with core_config.config_edit() as cfg:
            section = cfg.get("trade_alerts", {})
            if not (section.get("inventory_txt") or section.get("wanted_txt")):
                return {}
            try:
                data = _catalog.get_catalog()
            except Exception as e:
                return {"error": f"catalog fetch failed: {e}"}
            done = _catalog.migrate_lists(cfg, _catalog.build_name_index(data))
            pending = []
            for txt_key, id_key in (("inventory_txt", "inventory_ids"),
                                    ("wanted_txt", "wanted_ids")):
                if id_key in done:
                    section[txt_key] = ""
                elif (section.get(txt_key) or "").strip():
                    pending.append(txt_key)
            if pending:
                done["pending_txt"] = pending
            core_config.save_config(cfg)
            return done

    @app.get("/api/inventory")
    def get_inventory():
        from core import catalog as _catalog
        from core import inventory as _inv
        from core import routility_aliases as _routility_aliases
        from core import thumbs as _thumbs
        cfg = core_config.ensure_ready()
        player_id = (cfg.get("poster", {}) or {}).get("player_id")
        if not player_id:
            return jsonify({"error": "player ID not set (Settings)"}), 400
        migrated = _ensure_migrated()
        if migrated.get("error"):
            return jsonify({"error": migrated["error"]}), 502
        cookie = (cfg.get("poster", {}) or {}).get("roblox_cookie") or ""
        from services.registry import registry
        poster = registry.get("poster")
        inventory_revision = poster._begin_inventory_refresh()
        # catalog + inventory are independent calls (~0.4s + ~0.7s); running
        # them serially doubled the wait for no reason
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(1) as ex:
            cat_fut = ex.submit(_catalog.get_catalog)
            try:
                copies = _inv.fetch_collectibles(player_id, cookie)
            except _inv.InventoryError as e:
                return jsonify({"error": str(e)}), 502
            try:
                catalog = cat_fut.result()
            except Exception as e:
                return jsonify({"error": f"catalog fetch failed: {e}"}), 502
        snapshot = poster._publish_inventory(copies, catalog, player_id, inventory_revision,
                                             warning="" if cookie else _inv.PUBLIC_INVENTORY_WARNING)
        if snapshot["player_id"] != str(player_id):
            return jsonify({"error": "inventory account changed - refresh again"}), 409
        cards = [dict(card) for card in snapshot["cards"]]
        meta = _routility_aliases.get_items()
        aliases = {key: value["aliases"] for key, value in meta.items()}
        badges = {key: value["badges"] for key, value in meta.items()}
        explicit = {key for key, value in meta.items() if value["bundle"]}
        bundles = set(_catalog.bundle_ids()) | {card["id"] for card in cards if card.get("is_bundle")}
        for card in cards:
            card["search_aliases"] = ([] if card["id"] in bundles and card["id"] not in explicit
                                      else aliases.get(str(card["id"]), []))
            card["badges"] = _catalog.merge_badges(card.get("rare"), card.get("projected"),
                                                   badges.get(str(card["id"])))
        thumbs = _thumbs.fetch_thumbnails([card["id"] for card in cards], bundle_ids=bundles)
        for card in cards:
            card["image_url"] = thumbs.get(card["id"], "")
        return jsonify(dict(snapshot, cards=cards, migrated=migrated))

    @app.get("/api/poster/inventory")
    def poster_inventory():
        from services.registry import registry
        from core import catalog as _catalog
        from core import thumbs
        from core import routility_aliases
        service = registry.get("poster")
        snapshot = getattr(service, "_inventory_snapshot", None)
        cfg = core_config.ensure_ready().get("poster") or {}
        player_id = cfg.get("player_id")
        if not snapshot or snapshot["player_id"] != str(player_id):
            return jsonify({"error": "no current inventory snapshot"}), 404
        cards = [dict(card) for card in snapshot["cards"]]
        meta = routility_aliases.get_items()
        aliases = {key: value["aliases"] for key, value in meta.items()}
        badges = {key: value["badges"] for key, value in meta.items()}
        explicit = {key for key, value in meta.items() if value["bundle"]}
        bundles = {card["id"] for card in cards if card.get("is_bundle")}
        for card in cards:
            card["search_aliases"] = ([] if card["id"] in bundles and card["id"] not in explicit
                                      else aliases.get(str(card["id"]), []))
            card["badges"] = _catalog.merge_badges(card.get("rare"), card.get("projected"),
                                                   badges.get(str(card["id"])))
        images = thumbs.fetch_thumbnails([card["id"] for card in cards], bundle_ids=bundles)
        for card in cards:
            card["image_url"] = images.get(card["id"], "")
        return jsonify(dict(snapshot, cards=cards))

    @app.get("/api/catalog/prices")
    def catalog_prices():
        from core.routility_aliases import get_prices
        return jsonify({"prices": get_prices()})

    @app.get("/api/catalog/choices")
    def catalog_choices():
        """Only the searchable fields. Resolve art separately for visible rows."""
        from core import catalog as _catalog
        from core import routility_aliases
        try:
            catalog = _catalog.get_catalog()
        except Exception:
            return jsonify({"error": "Catalog unavailable"}), 502
        meta = routility_aliases.get_items()
        lookup = _catalog.CatalogLookup(
            catalog, bundle_ids=_catalog.catalog_bundles(catalog),
            routility_aliases={key: value["aliases"] for key, value in meta.items()},
            explicit_bundle_ids={key for key, value in meta.items() if value["bundle"]})
        rows = [{"id": key, "name": entry[0], "acronym": entry[1] or "",
                 "search_aliases": lookup.aliases(key)}
                for key, entry in catalog.items()
                if isinstance(entry, list) and len(entry) >= 4 and isinstance(entry[0], str)]
        return jsonify({"rows": rows})

    @app.get("/api/catalog/search")
    def catalog_search():
        from core import catalog as _catalog
        from core import thumbs as _thumbs
        from core import routility_aliases
        q = request.args.get("q", "")
        try:
            limit = min(int(request.args.get("limit", 100) or 100), 100)
            offset = max(int(request.args.get("offset", 0) or 0), 0)
        except (TypeError, ValueError):
            limit, offset = 100, 0
        cfg = core_config.ensure_ready()
        migrated = _ensure_migrated()
        if migrated.get("error"):
            return jsonify({"error": migrated["error"]}), 502
        try:
            catalog = _catalog.get_catalog()
        except Exception as e:
            return jsonify({"error": f"catalog fetch failed: {e}"}), 502
        meta = routility_aliases.get_items()
        rows = _catalog.search_catalog(
            q, catalog, limit, offset,
            routility_aliases={key: value["aliases"] for key, value in meta.items()},
            routility_badges={key: value["badges"] for key, value in meta.items()},
            explicit_bundle_ids={key for key, value in meta.items() if value["bundle"]},
            bundle_ids=_catalog.bundle_ids())
        thumbs = _thumbs.fetch_thumbnails([r["id"] for r in rows],
                                          bundle_ids=_catalog.bundle_ids())
        for row in rows:
            row["image_url"] = thumbs.get(row["id"], "")
        return jsonify({"rows": rows, "migrated": migrated})

    @app.post("/api/catalog/lookup")
    def catalog_lookup():
        """Bulk id -> card resolution (name/value/rap/thumb) for the deals
        snipe picker + staged App Export set. One catalog read + one batched
        thumbnail fetch, never per-id requests."""
        from core import catalog as _catalog
        from core import thumbs as _thumbs
        from core import routility_aliases
        body = request.get_json(silent=True) or {}
        raw_ids = body.get("ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            return jsonify({"error": "need {ids: [...]}", "rows": []}), 400
        want = {str(i) for i in raw_ids[:5000]}
        cfg = core_config.ensure_ready()
        try:
            catalog = _catalog.get_catalog()
        except Exception as e:
            return jsonify({"error": f"catalog fetch failed: {e}"}), 502
        meta = routility_aliases.get_items()
        aliases = {key: value["aliases"] for key, value in meta.items()}
        badges = {key: value["badges"] for key, value in meta.items()}
        explicit = {key for key, value in meta.items() if value["bundle"]}
        bundles = _catalog.bundle_ids()
        lookup = _catalog.CatalogLookup(catalog, routility_aliases=aliases,
                                        routility_badges=badges, bundle_ids=bundles,
                                        explicit_bundle_ids=explicit)
        rows = []
        for i in sorted(want):
            entry = lookup.get(i)
            if entry:
                entry["id"] = i
                rows.append(entry)
        thumbs = _thumbs.fetch_thumbnails([r["id"] for r in rows],
                                          bundle_ids=bundles)
        for row in rows:
            row["image_url"] = thumbs.get(row["id"], "")
        return jsonify({"rows": rows})

    @app.post("/api/export/run")
    def export_run():
        """Re-run the extension's staged export filters against fresh catalog
        data (mirrors the Chrome extension's predicate server-side). Returns
        the fresh id list; the UI applies it like the Load button."""
        from core import filter_export as _fx
        cfg = core_config.ensure_ready()
        filters = ((cfg.get("adurite", {}) or {})
                   .get("pending_app_export", {}) or {}).get("filters")
        if not isinstance(filters, dict) or not filters:
            return jsonify({"error": "Choose Stage in the GitHub Catalog companion first."}), 400
        body = request.get_json(silent=True)
        if isinstance(body, dict) and "filters" in body and body["filters"] != filters:
            return jsonify({"error": "Catalog changed. Review the new export and retry."}), 409
        # Applying only the supported subset could silently expand a watchlist.
        _, skipped = _fx.build_filter(filters)
        if skipped:
            return jsonify({"error": "Some filters require Catalog. Choose Load staged items instead."}), 422
        try:
            blob = _fx.get_blob()
        except Exception:
            return jsonify({"error": "Catalog unavailable. Retry or choose Load staged items."}), 502
        ids, skipped = _fx.evaluate_filters(filters, blob)
        return jsonify({"ids": ids, "skipped": skipped})

    # ---- blacklist (Discord alert link lands here) ----
    _BL_PAGE = ("background:#0e1116;color:#e6edf3;font:16px sans-serif;"
                "text-align:center;padding-top:80px")

    @app.get("/api/blacklist")
    def blacklist_confirm():
        """Discord's link button opens here. Read-only: it renders a confirm
        form, so a link preview / unfurl can never blacklist anything."""
        from html import escape as _esc
        try:
            item_id = int(request.args.get("item_id", ""))
        except (TypeError, ValueError):
            return "<h3>Missing or invalid item_id.</h3>", 400
        name = str(request.args.get("name") or "").strip()
        label = f"{name} ({item_id})" if name else f"item {item_id}"
        return (f"<!doctype html><meta charset='utf-8'>"
                f"<body style='{_BL_PAGE}'>"
                f"<form method='post' action='/api/blacklist'>"
                f"<input type='hidden' name='item_id' value='{item_id}'>"
                f"<input type='hidden' name='name' value='{_esc(name)}'>"
                f"<p>Blacklist <b>{_esc(label)}</b>?</p>"
                f"<button type='submit' style='padding:8px 16px;font:inherit'>"
                f"Blacklist it</button></form></body>")

    @app.post("/api/blacklist")
    def blacklist_item():
        """Applies the blacklist. POST only, so a plain link can never do it."""
        from html import escape as _esc
        form = request.form or {}
        try:
            item_id = int(form.get("item_id", ""))
        except (TypeError, ValueError):
            return "<h3>Missing or invalid item_id.</h3>", 400
        name = str(form.get("name") or "").strip()
        label = f"{name} ({item_id})" if name else f"item {item_id}"
        with core_config.config_edit() as cfg:
            bl = [int(i) for i in (cfg.get("adurite", {}) or {})
                  .get("blacklist_ids", []) or []]
            was_new = item_id not in bl
            if was_new:
                bl.append(item_id)
                cfg.setdefault("adurite", {})["blacklist_ids"] = bl
                core_config.save_config(cfg)
            from core import debug as _debug
            _debug.dlog("server", f"blacklisted {label} via discord link")
        msg = "Blacklisted." if was_new else "Already blacklisted."
        return (f"<!doctype html><meta charset='utf-8'>"
                f"<body style='{_BL_PAGE}'>"
                f"✓ {msg} <b>{_esc(name or str(item_id))}</b> — you can close this tab."
                f"</body>")

    @app.get("/api/alerts/mute")
    def alerts_mute_confirm():
        """The Discord 'Mute' button lands here. Read-only: it renders a
        confirm form, so a link preview can never mute anything."""
        from html import escape as _esc
        try:
            item_id = int(request.args.get("item_id", ""))
        except (TypeError, ValueError):
            return "<h3>Missing or invalid item_id.</h3>", 400
        name = str(request.args.get("name") or "").strip()
        label = f"{name} ({item_id})" if name else f"item {item_id}"
        return (f"<!doctype html><meta charset='utf-8'>"
                f"<body style='{_BL_PAGE}'>"
                f"<form method='post' action='/api/alerts/mute'>"
                f"<input type='hidden' name='item_id' value='{item_id}'>"
                f"<input type='hidden' name='name' value='{_esc(name)}'>"
                f"<p>Stop alerting on offers of <b>{_esc(label)}</b>?</p>"
                f"<button type='submit' style='padding:8px 16px;font:inherit'>"
                f"Mute it</button></form></body>")

    @app.post("/api/alerts/mute")
    def alerts_mute_item():
        """Drops the item from trade_alerts.wanted_ids. POST only."""
        from html import escape as _esc
        form = request.form or {}
        try:
            item_id = int(form.get("item_id", ""))
        except (TypeError, ValueError):
            return "<h3>Missing or invalid item_id.</h3>", 400
        name = str(form.get("name") or "").strip()
        label = f"{name} ({item_id})" if name else f"item {item_id}"
        with core_config.config_edit() as cfg:
            ta = cfg.setdefault("trade_alerts", {})
            wanted = [int(i) for i in (ta.get("wanted_ids") or [])]
            was_listed = item_id in wanted
            if was_listed:
                ta["wanted_ids"] = [i for i in wanted if i != item_id]
                inv = {int(i) for i in (ta.get("inventory_ids") or [])}
                if item_id not in inv:
                    (ta.get("value_filters") or {}).pop(str(item_id), None)
                    if (item_filters := ad_valuation.item_filters(ta)) is not None:
                        ta["item_value_filters"] = {key: bounds for key, bounds in item_filters.items()
                                                    if key != str(item_id)}
                core_config.save_config(cfg)
            from core import debug as _debug
            _debug.dlog("server", f"muted {label} via discord link")
        msg = "Muted." if was_listed else "Not on the wanted list."
        return (f"<!doctype html><meta charset='utf-8'>"
                f"<body style='{_BL_PAGE}'>"
                f"✓ {msg} <b>{_esc(name or str(item_id))}</b> — you can close this tab."
                f"</body>")

    # ---- trade loops (poster) ----
    _safe_name = poster_loops.safe_save_name
    loop_saves_lock = Lock()

    @app.before_request
    def _validate_loop_provider():
        if request.path == "/api/loops" or request.path.startswith("/api/loops/"):
            provider = request.args.get("provider")
            if provider is not None and provider not in poster_loops.PROVIDERS:
                return jsonify({"error": "Unknown posting site."}), 400

    @app.get("/api/tags")
    def get_tags():
        from rolimons_api import TAG_MAP
        icons = {"upgrade": "tradetagupgrade-420.png",
                 "downgrade": "tradetagdowngrade-420.png",
                 "any": "tradetagany-420.png",
                 "demand": "tradetagdemand-420.png",
                 "rap": "tradetagrap-420.png",
                 "wishlist": "tradetagwishlist-420.png",
                 "robux": "tradetagrobux-420.png",
                 "adds": "tradetagadds-420.png",
                 "projecteds": "tradetagprojecteds-420.png",
                 "rare items": "tradetagrares-420.png"}
        base = "https://www.rolimons.com/images/"
        seen, out = set(), []
        for label, tag_id in sorted(TAG_MAP.items(), key=lambda kv: kv[1]):
            if tag_id in seen or label not in icons:
                continue  # dupes + "rap items"/aliases have no icon
            seen.add(tag_id)
            out.append({"id": tag_id, "label": label,
                        "icon": base + icons[label]})
        return jsonify(out)

    @app.get("/api/loops")
    def list_loops():
        provider = request.args.get("provider")
        entries = {}
        for scope in ((None, provider) if provider else (None,)):
            for fname in os.listdir(poster_loops.saves_dir(scope)):
                if not fname.endswith(".json"):
                    continue
                name = fname[:-5]
                try:
                    data = poster_loops.read_save(name, scope)
                except (OSError, ValueError):
                    continue
                loops = poster_loops.read_saved_loops(data, scope)
                count = len(loops[provider]) if provider else sum(map(len, loops.values()))
                record = {"name": name, "count": count, "created": data.get("created", 0)}
                if provider and not scope:
                    if not count:
                        continue
                    record["legacy"] = True
                entries[name] = record
        return jsonify({"loops": [entries[name] for name in sorted(entries)]})

    @app.get("/api/loops/<name>")
    def get_loop(name):
        provider = request.args.get("provider")
        try:
            legacy = False
            try:
                data = poster_loops.read_save(name, provider)
            except FileNotFoundError:
                if not provider:
                    raise
                data = poster_loops.read_save(name)
                legacy = True
            if provider:
                stored_site = None if legacy else provider
                trades = poster_loops.read_saved_loops(data, stored_site)[provider]
                if legacy and not trades:
                    return jsonify({"error": "loop not found"}), 404
                return jsonify({"name": name, "trades": trades, "legacy": legacy})
            return jsonify(data)
        except (OSError, ValueError):
            return jsonify({"error": "loop not found"}), 404

    @app.post("/api/loops")
    def save_loop():
        """Save a loop. Overwriting one that already exists has to be asked
        for: without this, reusing a name silently destroyed the old loop."""
        body = request.get_json(silent=True) or {}
        provider = request.args.get("provider")
        if not isinstance(body, dict):
            return jsonify({"error": "Provide a save name and the trade loops."}), 400
        name = poster_loops.safe_save_name(body.get("name"))
        trades = body.get("trades")
        if not name:
            return jsonify({"error": "Enter a save name."}), 400
        if provider:
            if not isinstance(trades, list) or any(not isinstance(trade, dict) for trade in trades):
                return jsonify({"error": "Provide the site's list of trades."}), 400
            loops = {site: trades if site == provider else [] for site in poster_loops.PROVIDERS}
            error = _poster_loops_error(loops)
            payload = {"trades": trades}
        elif "trade_loops" in body:
            loops = body["trade_loops"]
            error = _poster_loops_error(loops)
            payload = {"trade_loops": loops}
        elif isinstance(trades, list):
            error = _loop_currency_error(trades)
            payload = {"trades": trades}
        else:
            return jsonify({"error": "Provide the trade loops."}), 400
        if error:
            return jsonify({"error": error}), 400
        path = poster_loops.save_path(name, provider)
        with loop_saves_lock:
            if os.path.exists(path) and not body.get("overwrite"):
                return jsonify({"error": "a loop with that name already exists",
                                "exists": True}), 409
            tmp = f"{path}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"name": name, "created": body.get("created", 0),
                           **payload}, f, indent=2)
            os.replace(tmp, path)
        return jsonify({"ok": True, "name": name})

    @app.post("/api/loops/rename")
    def rename_loop():
        """Rename a saved loop. Refuses to clobber an existing one."""
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return jsonify({"error": "need {from, to}"}), 400
        src = poster_loops.safe_save_name(body.get("from"))
        dst = poster_loops.safe_save_name(body.get("to"))
        if not src or not dst:
            return jsonify({"error": "need {from, to}"}), 400
        provider = request.args.get("provider")
        src_p = poster_loops.save_path(src, provider)
        dst_p = poster_loops.save_path(dst, provider)
        with loop_saves_lock:
            if not os.path.exists(src_p):
                return jsonify({"error": "loop not found"}), 404
            if src != dst and os.path.exists(dst_p):
                return jsonify({"error": f'a loop named "{dst}" already exists'}), 409
            try:
                os.replace(src_p, dst_p)
            except OSError as e:
                return jsonify({"error": str(e)}), 400
        from core import debug as _debug
        _debug.dlog("server", f"loop renamed: {src} -> {dst}")
        return jsonify({"ok": True, "name": dst})

    @app.delete("/api/loops/<name>")
    def delete_loop(name):
        path = poster_loops.save_path(name, request.args.get("provider"))
        with loop_saves_lock:
            try:
                os.remove(path)
            except OSError:
                return jsonify({"error": "loop not found"}), 404
        return jsonify({"ok": True})

    # ---- discord sender ----
    def _discord():
        from core import discord_client
        return discord_client

    def _discord_ready():
        """Discord client + config, connecting first if the account is idle."""
        dc = _discord()
        cfg = core_config.ensure_ready().get("discord_sender", {}) or {}
        if not dc.manager.status().get("connected"):
            dc.manager.connect(cfg.get("token"))
        return dc, cfg

    @app.get("/api/discord/state")
    def discord_state():
        out = _discord().manager.status()
        sender = _svc("dsender")
        out["sender_running"] = bool(sender and sender.is_running())
        return jsonify(out)

    @app.post("/api/discord/connect")
    def discord_connect():
        dc = _discord()
        body = request.get_json(silent=True) or {}
        token = body.get("token")
        if not isinstance(token, str) or not token.strip():
            token = (core_config.ensure_ready().get("discord_sender", {}) or {}).get("token")
        try:
            # wait=False: the gateway login takes ~9s and the UI already polls
            # /state for connecting/connected/error - don't hold the request
            out = dc.manager.connect(token, wait=False)
        except dc.DiscordError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify(out)

    @app.post("/api/discord/disconnect")
    def discord_disconnect():
        dc = _discord()
        sender = _svc("dsender")
        if sender and sender.is_running():
            return jsonify({"error": "Stop sending before reconnecting Discord."}), 409
        try:
            dc.manager.disconnect()
        except dc.DiscordError as error:
            return jsonify({"error": str(error)}), 409
        return jsonify({"ok": True})

    @app.get("/api/discord/guilds")
    def discord_guilds():
        dc = _discord()
        try:
            dc2, _ = _discord_ready()
            return jsonify({"guilds": dc2.manager.guilds(),
                            "folders": dc2.manager.folders()})
        except dc.DiscordError as e:
            return jsonify({"error": str(e)}), 502

    @app.get("/api/discord/channels")
    def discord_channels():
        dc = _discord()
        guild_id = request.args.get("guild_id", "")
        if not guild_id.isdigit():
            return jsonify({"error": "guild_id must be a number"}), 400
        try:
            dc2, _ = _discord_ready()
            return jsonify({"groups": dc2.manager.channels(guild_id)})
        except dc.DiscordError as e:
            return jsonify({"error": str(e)}), 502

    @app.post("/api/discord/attachment")
    def discord_attachment_upload():
        dc = _discord()
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            return jsonify({"error": "no file"}), 400
        try:
            name = dc.store_attachment(upload.filename, upload)
        except ValueError as e:            # bad extension / over the size cap
            return jsonify({"error": str(e)}), 400
        return jsonify({"name": name})

    @app.post("/api/discord/attachment/prune")
    def discord_attachment_prune():
        """Delete stored files nothing references any more, and drop config
        references to files that no longer exist: removing a chip only
        edits the config list, so both directions used to linger forever."""
        dc = _discord()
        with core_config.config_edit() as cfg:
            try:
                dropped = dc.drop_dead_attachment_refs(cfg)
            except (OSError, ValueError):
                return jsonify(
                    {"error": "could not repair saved setup references"}), 500
            if dropped:
                core_config.save_config(cfg)
            removed = dc.prune_attachments(cfg)
        return jsonify({"removed": removed, "dropped": dropped})

    @app.get("/api/discord/attachment/<name>")
    def discord_attachment_get(name):
        dc = _discord()
        path = dc.attachment_path(name)
        if not os.path.exists(path):
            return jsonify({"error": "not found"}), 404
        return send_file(path, max_age=0)

    # ---- image proxy: disk-cached CDN bytes (thumbnails send no CORS) ----
    @app.get("/api/img")
    def img_proxy():
        u = request.args.get("u", "")
        if not imgcache.allowed(u):
            return ("bad url", 400)
        p = imgcache.get(u)
        if not p:
            return ("", 502)
        resp = send_file(p, mimetype=imgcache.mimetype(p))
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp

    @app.post("/api/img/warm")
    def img_warm():
        """Pre-fill the disk cache for urls the page is about to render -
        the pool outruns the browser's 6-connection cap."""
        urls = (request.get_json(silent=True) or {}).get("urls") or []
        imgcache.warm(urls[:512])
        return ("", 204)

    # ---- saved setups, one file each (data\discord setups) ----
    @app.get("/api/discord/saves")
    def discord_saves_list():
        """Migrate any setups still in the config, then list what is on disk.

        Migration only runs while the config holds profiles and the folder
        holds no files, so it cannot fire twice and cannot clobber work."""
        dc = _discord()
        with core_config.config_edit() as cfg:
            moved = dc.migrate_setups_from_config(cfg)
            if moved:
                # files confirmed written, so the config copy is now redundant
                cfg.setdefault("discord_sender", {})["profiles"] = []
                core_config.save_config(cfg)
            from core import debug as _debug
            _debug.dlog("server", f"discord setups: migrated {moved} from config")
        return jsonify({"setups": dc.list_setups(), "migrated": moved})

    @app.get("/api/discord/saves/<name>")
    def discord_saves_get(name):
        data = _discord().read_setup(name)
        if data is None:
            return jsonify({"error": "setup not found"}), 404
        return jsonify(data)

    @app.post("/api/discord/saves")
    def discord_saves_write():
        """Save or overwrite a setup. overwrite=True is only recorded so the
        UI can say what it replaced; the write itself is the same either way."""
        body = request.get_json(silent=True) or {}
        name = _safe_name(body.get("name"))
        data = body.get("data")
        if not name or not isinstance(data, dict):
            return jsonify({"error": "need {name, data}"}), 400
        dc = _discord()
        with dc.setup_edit():
            if not body.get("overwrite") and os.path.exists(
                    os.path.join(dc.setups_dir(), name + ".json")):
                return jsonify({"error": "a setup with that name already exists",
                                "exists": True}), 409
            if len(dc.list_setups()) >= dc.SETUP_MAX and not os.path.exists(
                    os.path.join(dc.setups_dir(), name + ".json")):
                return jsonify({"error": "%d setups max" % dc.SETUP_MAX}), 400
            data.setdefault("name", name)
            data.setdefault("created", 0)
            try:
                dc.write_setup(name, data)
            except (OSError, ValueError) as e:
                return jsonify({"error": str(e)}), 400
        from core import debug as _debug
        _debug.dlog("server", f"discord setup saved: {name}")
        return jsonify({"ok": True, "name": name})

    @app.post("/api/discord/saves/rename")
    def discord_saves_rename():
        body = request.get_json(silent=True) or {}
        src, dst = _safe_name(body.get("from")), _safe_name(body.get("to"))
        if not src or not dst:
            return jsonify({"error": "need {from, to}"}), 400
        ok, msg = _discord().rename_setup(src, dst)
        if not ok:
            # 409 when the destination is taken, so the UI can say so plainly
            return jsonify({"error": msg}), (409 if "already exists" in msg else 400)
        return jsonify({"ok": True, "name": msg})

    @app.delete("/api/discord/saves/<name>")
    def discord_saves_delete(name):
        cfg = core_config.ensure_ready()
        ok, msg = _discord().delete_setup(name)
        if not ok:
            return jsonify({"error": msg}), 404
        _discord().prune_attachments(cfg)
        from core import debug as _debug
        _debug.dlog("server", f"discord setup deleted: {name}")
        return jsonify({"ok": True})

    @app.post("/api/discord/send-test")
    def discord_send_test():
        dc = _discord()
        cfg = core_config.ensure_ready().get("discord_sender", {}) or {}
        if not cfg.get("channel_id"):
            return jsonify({"error": "no channel selected",
                            "outcome": "rejected"}), 400
        dispatched = False
        try:
            from core import sender_channel
            body = request.get_json(silent=True) or {}
            channel = cfg["channel_id"]
            if not isinstance(body, dict) or body.get("channel_id", channel) != channel:
                raise dc.DiscordError("Channel changed. Check the selection.")
            target = sender_channel.resolve(channel)
            if target:
                dispatched = True
                out = sender_channel.send(target, cfg)
            else:
                _discord_ready()
                files = [dc.attachment_path(n) for n in (cfg.get("attachments") or [])]
                files = [p for p in files if os.path.exists(p)]
                dispatched = True
                out = dc.manager.send(channel, cfg.get("message") or "", files)
        except dc.DiscordError as e:
            return jsonify({"error": str(e),
                            "outcome": e.outcome if dispatched else "rejected"}), 502
        return jsonify({"ok": True, "id": out.get("id"),
                        "outcome": "acknowledged"})

    # ---- generic service control ----
    def _svc(name):
        from services.registry import registry
        return registry.get(name)

    @app.post("/api/<name>/start")
    def svc_start(name):
        svc = _svc(name)
        if svc is None:
            return jsonify({"error": f"unknown service '{name}'"}), 404
        options = request.get_json(silent=True) if name == "dsender" else None
        try:
            if isinstance(options, dict) and "channel_id" in options:
                channel = options["channel_id"]
                if not channel or channel != core_config.ensure_ready()["discord_sender"]["channel_id"]:
                    return jsonify({"error": "Channel changed. Check the selection."}), 409
                started = svc.start(expected_channel=channel, resume=options.get("resume") is True)
            elif isinstance(options, dict) and options.get("resume") is True:
                started = svc.start(resume=True)
            else:
                started = svc.start()
        except Exception as e:
            return jsonify({"error": str(e)}), 500
        if not started:
            # start() returns False while the old thread is still alive: the
            # old thread either keeps running (stop was a no-op mid-post) or
            # is exiting. Say which instead of a silent fake success.
            if svc.is_running():
                return jsonify({"error": "already running"}), 409
            return jsonify({"error": "previous run still stopping - "
                                     "try again in a few seconds"}), 409
        from core import debug as _debug
        _debug.dlog("server", f"service '{name}' start requested")
        return jsonify({"ok": True})

    @app.post("/api/<name>/stop")
    def svc_stop(name):
        svc = _svc(name)
        if svc is None:
            return jsonify({"error": f"unknown service '{name}'"}), 404
        svc.stop()
        from core import debug as _debug
        _debug.dlog("server", f"service '{name}' stop requested")
        return jsonify({"ok": True})

    @app.get("/api/<name>/status")
    def svc_status(name):
        svc = _svc(name)
        if svc is None:
            return jsonify({"running": False, "phase": "unavailable"})
        return jsonify(svc.status())

    @app.get("/api/<name>/log")
    def svc_log(name):
        svc = _svc(name)
        if svc is None:
            return jsonify({"lines": []})
        return jsonify({"lines": svc.log_tail()})

    @app.before_request
    def _req_timer():
        g._req_t0 = time.perf_counter()

    @app.after_request
    def _no_store(resp):
        t0 = getattr(g, "_req_t0", None)
        if t0 is not None:
            ms = (time.perf_counter() - t0) * 1000
            if ms >= 250:  # slow requests only - /api/img hits would flood the log
                print(f"[req] {request.method} {request.path} -> "
                      f"{resp.status_code} in {ms:.0f}ms")
        resp.headers.setdefault("Cache-Control", "no-store")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        # Later-registered hooks run first. Keep the offline webview's stricter policy.
        policy = resp.headers.get("Content-Security-Policy", "form-action 'self'")
        resp.headers["Content-Security-Policy"] = policy + "; frame-ancestors 'none'; base-uri 'self'"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    return app
