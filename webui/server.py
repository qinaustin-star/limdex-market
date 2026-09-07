"""WebUI server for the Rolimons App - Flask routes behind the pywebview window.

Tabs: Ad Poster | Trade Alerts | Adurite Deals | Settings.
Service threads register themselves in services.registry by name
("poster" | "alerts" | "deals"); start/stop/status/log routes are generic.
"""
import os
import time

from flask import Flask, jsonify, request, render_template, Response

from core import config as core_config
from core import state


def _tail(path, n=200):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        return lines[-n:]
    except OSError:
        return []


def create_app():
    app = Flask(__name__)

    import services  # registers service singletons into the registry
    services.register_all()

    @app.get("/")
    def index():
        return render_template("index.html")

    # ---- config ----
    @app.get("/api/config")
    def get_config():
        return jsonify(core_config.ensure_ready())

    @app.get("/api/config/path")
    def get_config_path():
        return jsonify({"path": core_config.config_path()})

    @app.post("/api/config")
    def post_config():
        body = request.get_json(force=True, silent=True) or {}
        if not isinstance(body, dict) or not body:
            return jsonify({"error": "body must be a JSON object"}), 400
        cfg = core_config.ensure_ready()
        for section, values in body.items():
            if section in ("schema_version",):
                continue
            if section not in cfg or not isinstance(values, dict):
                continue
            cfg[section].update(values)
        core_config.save_config(cfg)
        from core import debug as _debug
        _debug.dlog("server", f"config saved: sections={sorted(body.keys())}")
        return jsonify({"ok": True})

    # ---- inventory + catalog (trade-alert list pickers) ----
    def _ensure_migrated(cfg):
        """One-time txt -> id migration; returns {id_key: (matched, missed)}."""
        from core import catalog as _catalog
        section = cfg.get("trade_alerts", {})
        if not (section.get("inventory_txt") or section.get("wanted_txt")):
            return {}
        try:
            data = _catalog.get_catalog()
        except Exception as e:
            return {"error": f"catalog fetch failed: {e}"}
        done = _catalog.migrate_lists(cfg, _catalog.build_name_index(data))
        section["inventory_txt"] = ""
        section["wanted_txt"] = ""
        core_config.save_config(cfg)
        return done

    @app.get("/api/inventory")
    def get_inventory():
        from core import catalog as _catalog
        from core import inventory as _inv
        from core import thumbs as _thumbs
        cfg = core_config.ensure_ready()
        player_id = (cfg.get("poster", {}) or {}).get("player_id")
        if not player_id:
            return jsonify({"error": "player ID not set (Settings)"}), 400
        migrated = _ensure_migrated(cfg)
        if migrated.get("error"):
            return jsonify({"error": migrated["error"]}), 502
        try:
            catalog = _catalog.get_catalog()
        except Exception as e:
            return jsonify({"error": f"catalog fetch failed: {e}"}), 502
        cookie = (cfg.get("poster", {}) or {}).get("roblox_cookie") or ""
        try:
            copies = _inv.fetch_collectibles(player_id, cookie)
        except _inv.InventoryError as e:
            return jsonify({"error": str(e)}), 502
        thumbs = _thumbs.fetch_thumbnails([c["asset_id"] for c in copies])
        cards = _inv.enrich_inventory(copies, catalog, thumbs)
        return jsonify({"cards": cards, "migrated": migrated})

    @app.get("/api/catalog/search")
    def catalog_search():
        from core import catalog as _catalog
        from core import thumbs as _thumbs
        q = request.args.get("q", "")
        try:
            limit = min(int(request.args.get("limit", 100) or 100), 100)
        except (TypeError, ValueError):
            limit = 100
        cfg = core_config.ensure_ready()
        migrated = _ensure_migrated(cfg)
        if migrated.get("error"):
            return jsonify({"error": migrated["error"]}), 502
        try:
            catalog = _catalog.get_catalog()
        except Exception as e:
            return jsonify({"error": f"catalog fetch failed: {e}"}), 502
        rows = _catalog.search_catalog(q, catalog, limit)
        thumbs = _thumbs.fetch_thumbnails([r["id"] for r in rows])
        for row in rows:
            row["image_url"] = thumbs.get(row["id"], "")
        return jsonify({"rows": rows, "migrated": migrated})

    # ---- generic service control ----
    def _svc(name):
        from services.registry import registry
        return registry.get(name)

    @app.post("/api/<name>/start")
    def svc_start(name):
        svc = _svc(name)
        if svc is None:
            return jsonify({"error": f"unknown service '{name}'"}), 404
        try:
            svc.start()
        except Exception as e:
            return jsonify({"error": str(e)}), 500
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

    # ---- app log tail (main.py stdout) ----
    @app.get("/api/applog")
    def applog():
        base = (os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        return jsonify({"lines": _tail(os.path.join(base, "app.log"))})

    @app.after_request
    def _no_store(resp):
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    return app
