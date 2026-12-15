"""Tests for /api/config secret masking (no network, temp data dir)."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import config as core_config
from core import poster_loops, routility_ads, state
from webui import server as srv

COOKIE = "REAL-ROBLOSECURITY-VALUE"
JWT = "eyJhbGciOiJIUzI1NiJ9.payload.sig"
HOOK = "https://discord.com/api/webhooks/123/abc"


class TestConfigMasking(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_cfgapi_")
        patcher = mock.patch.object(state, "data_dir", lambda: self._tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        # the one-shot seed reads the ORIGINAL sibling scripts; block it so the
        # fixture below is what the app sees
        seed = mock.patch.object(core_config, "seed_from_originals",
                                 lambda: None)
        seed.start()
        self.addCleanup(seed.stop)
        cfg = core_config.ensure_ready(force=True)
        cfg["poster"]["roblox_cookie"] = COOKIE
        cfg["poster"]["roli_verification"] = JWT
        cfg["app"]["webhook_url"] = HOOK
        cfg["adurite"]["cookies"] = {"session": "SECRET-SESSION"}
        core_config.save_config(cfg)
        self.app = srv.create_app().test_client()

    def _get(self, url):
        return self.app.get(url).get_json()

    def test_extra_limit_off_preserves_percentage(self):
        self.assertEqual(self._post({'trade_alerts': {'max_side_ratio': 150, 'max_side_ratio_enabled': False}}).status_code, 200)
        saved = core_config.ensure_ready()['trade_alerts']
        self.assertEqual(saved['max_side_ratio'], 150)
        self.assertFalse(saved['max_side_ratio_enabled'])

    def test_extra_limit_rejects_invalid_switch(self):
        self.assertEqual(self._post({'trade_alerts': {'max_side_ratio_enabled': 'false'}}).status_code, 400)

    def test_public_uaid_filter_is_opt_in_and_persists_independently(self):
        key = "public_uaid_only"
        self.assertIs(self._get("/api/config")["adurite"][key], False)
        self.assertEqual(self._post({"adurite": {key: True}}).status_code, 200)
        for invalid in ("false", None, 0, 1, {}):
            self.assertEqual(self._post({"adurite": {key: invalid}}).status_code, 400)
        self.assertEqual(self._post({"adurite": {"helper_auto": False}}).status_code, 200)
        self.assertIs(core_config.ensure_ready()["adurite"][key], True)
        self.assertEqual(self._post({"adurite": {key: False}}).status_code, 200)
        self.assertIs(self._get("/api/config")["adurite"][key], False)

    def test_adurite_rate_cap_preserves_lower_rates_and_rejects_invalid_patches(self):
        for rate in (10, 3.2567):
            self.assertEqual(self._post({"adurite": {"max_rate": rate}}).status_code, 200)
            self.assertEqual(self._get("/api/config")["adurite"]["max_rate"], rate)
        for bad in (10.0001, 10**500, 0, -1, float("inf"), float("nan"), True, None, "5", [], {}):
            with self.subTest(rate=bad):
                response = self._post({"adurite": {"max_rate": bad, "public_uaid_only": True}})
                self.assertEqual(response.status_code, 400)
                saved = core_config.ensure_ready()["adurite"]
                self.assertEqual(saved["max_rate"], 3.2567)
                self.assertFalse(saved["public_uaid_only"])
        for invalid in (None, [], "max_rate"):
            self.assertEqual(self._post({"adurite": invalid}).status_code, 400)

    def test_legacy_adurite_rates_are_bounded_without_rewriting_on_read(self):
        from services.adurite_deals import DealsService

        service = DealsService()
        path = Path(core_config.config_path())
        self.assertEqual(service._build_ctx({}, {})["max_rate"], 10)
        for old, expected in (("13.75", 10), ("4.321", 4.321), ("bad", 0),
                              (None, 0), (True, 0), (-1, 0), ("Infinity", 0)):
            with self.subTest(rate=old):
                cfg = {"adurite": {"max_rate": old}}
                original = json.dumps(cfg)
                path.write_text(original, encoding="utf-8")
                self.assertEqual(self._get("/api/config")["adurite"]["max_rate"], expected)
                self.assertEqual(path.read_text(encoding="utf-8"), original)
                self.assertEqual(service._build_ctx(cfg["adurite"], {})["max_rate"], expected)
                core_config.save_config(cfg)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["adurite"]["max_rate"], expected)

    def test_first_run_bounds_imported_adurite_rate(self):
        with mock.patch.object(core_config, "seed_from_originals", return_value={"adurite": {"max_rate": 21}}):
            self.assertEqual(core_config.ensure_ready(force=True)["adurite"]["max_rate"], 10)
        path = Path(core_config.config_path())
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["adurite"]["max_rate"], 10)
        cfg = core_config._upgrade_loaded({})
        cfg["adurite"]["max_rate"] = 1
        self.assertEqual(core_config._DEFAULTS["adurite"]["max_rate"], 10)

    def test_poster_snapshot_endpoint_reuses_inventory(self):
        from services.ad_poster import AdPosterService
        service = AdPosterService()
        service._publish_inventory([{'asset_id': '1', 'is_on_hold': False}], {}, 123)
        self._post({'poster': {'player_id': 123}})
        with mock.patch('services.registry.registry', {'poster': service}), \
             mock.patch('core.thumbs.fetch_thumbnails', return_value={'1': 'test-image'}), \
             mock.patch('core.routility_aliases.get_items', return_value={}), \
             mock.patch('core.inventory.fetch_collectibles') as fetch:
            response = self.app.get('/api/poster/inventory')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()['cards'][0]['image_url'], 'test-image')
            fetch.assert_not_called()
            self._post({'poster': {'player_id': 456}})
            self.assertEqual(self.app.get('/api/poster/inventory').status_code, 404)

    # ---- GET ----
    def test_plain_get_masks_secrets(self):
        body = self._get("/api/config")
        self.assertEqual(body["poster"]["roblox_cookie"], srv.MASK)
        self.assertEqual(body["poster"]["roli_verification"], srv.MASK)
        self.assertEqual(body["app"]["webhook_url"], srv.MASK)
        self.assertEqual(body["adurite"]["cookies"]["session"], srv.MASK)

    def test_plain_get_keeps_nonsecrets_readable(self):
        body = self._get("/api/config")
        self.assertEqual(body["poster"]["delay_minutes"], 24)
        self.assertNotIn("min_profit_percent", body["trade_alerts"])
        self.assertTrue(body["app"]["debug"] is False)

    def test_legacy_delay_is_inherited_once_then_each_site_can_save_its_own(self):
        cfg = core_config.ensure_ready()
        cfg["poster"].pop("routility_delay_minutes")
        cfg["poster"]["delay_minutes"] = 32
        core_config.save_config(cfg)
        self.assertEqual(self._get("/api/config")["poster"]["routility_delay_minutes"], 32)

        self.assertEqual(self._post({"poster": {"delay_minutes": 18}}).status_code, 200)
        self.assertEqual(self._get("/api/config")["poster"]["routility_delay_minutes"], 32)
        self.assertEqual(self._post({"poster": {"routility_delay_minutes": 41}}).status_code, 200)
        self.assertEqual(self._get("/api/config")["poster"]["delay_minutes"], 18)
        self.assertEqual(self._post({"poster": {"routility_delay_minutes": 14}}).status_code, 400)
        self.assertEqual(self._get("/api/config")["poster"]["routility_delay_minutes"], 41)

    def test_adds_defaults_on_and_persists_off_with_ranges(self):
        self.assertTrue(self._get("/api/config")["trade_alerts"]["include_requesting_adds"])
        filters = {"101": {"min": 30000, "max": None}}
        response = self._post({"trade_alerts": {
            "include_requesting_adds": False, "value_filters": filters}})
        self.assertEqual(response.status_code, 200)
        saved = core_config.ensure_ready()["trade_alerts"]
        self.assertFalse(saved["include_requesting_adds"])
        self.assertEqual(saved["value_filters"], filters)
        self._post({"trade_alerts": {"value_filters": {}}})
        saved = core_config.ensure_ready()["trade_alerts"]
        self.assertEqual(saved["value_filters"], {})
        self.assertFalse(saved["include_requesting_adds"])

    def test_empty_secret_stays_empty_not_masked(self):
        body = self._get("/api/config")
        self.assertEqual(body["poster"]["webhook_url"], "")

    def test_full_returns_real_values(self):
        body = self._get("/api/config?full=1")
        self.assertEqual(body["poster"]["roblox_cookie"], COOKIE)
        self.assertEqual(body["poster"]["roli_verification"], JWT)
        self.assertEqual(body["adurite"]["cookies"]["session"], "SECRET-SESSION")

    def test_alert_value_ranges_are_saved_independently(self):
        for basis, price in (("routility_value", 1500), ("routility_usd", 15)):
            result = self._post({"trade_alerts": {
                "alert_value_basis": basis,
                "value_filters_by_basis": {basis: {"101": {"max": price}}},
            }})
            self.assertEqual(result.status_code, 200)
        settings = self._get("/api/config")["trade_alerts"]
        self.assertEqual(settings["value_filters"], {})
        self.assertEqual(settings["display_value_basis"], "rolimons_value")
        self.assertEqual(settings["alert_value_basis"], "routility_usd")
        self.assertEqual(settings["value_filters_by_basis"]["routility_value"]["101"]["max"], 1500)
        self.assertEqual(settings["value_filters_by_basis"]["routility_usd"]["101"]["max"], 15)
    def test_manual_routility_session_is_write_only_and_can_return_to_sync(self):
        key = "routility_manual_session"
        Path(state.store_path("routility-session.json")).write_text(
            '{"session":"SYNCED"}', encoding="utf-8")
        self.assertEqual(self._post({"poster": {
            key: "Cookie: session=MANUAL; extra=a=b"
        }}).status_code, 200)
        for url in ("/api/config", "/api/config?full=1"):
            self.assertEqual(self._get(url)["poster"][key], srv.MASK)
        self.assertEqual(self._post({"poster": {key: srv.MASK}}).status_code, 200)
        self.assertEqual(routility_ads.load_session(self._stored("poster", key)),
                         {"session": "MANUAL", "extra": "a=b"})
        self.assertEqual(self._post({"poster": {key: None}}).status_code, 200)
        self.assertFalse(self._get("/api/config?full=1")["poster"][key])
        self.assertEqual(routility_ads.load_session(self._stored("poster", key)),
                         {"session": "SYNCED"})

    def test_exact_requested_robux_is_validated_for_live_and_saved_loops(self):
        trade = {"kind": "custom", "offering": [101], "request_robux": 1500}
        self.assertEqual(self._post({"poster": {"trade_loop": [trade]}}).status_code, 200)
        response = self.app.post("/api/loops", json={"name": "exact", "trades": [trade]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._get("/api/loops/exact")["trades"], [trade])
        for invalid in (-1, 1.5, True, "1500", 10**9 + 1):
            with self.subTest(invalid=invalid):
                bad = dict(trade, request_robux=invalid)
                self.assertEqual(self._post({"poster": {"trade_loop": [bad]}}).status_code, 400)
                response = self.app.post("/api/loops", json={"name": "bad", "trades": [bad]})
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self._stored("poster", "trade_loop"), [trade])

    def test_poster_saves_two_independent_loops_and_accepts_legacy_saves(self):
        shared = {"offering": [101], "asking_ids": [102]}
        exclusive = {"offering": [103], "request_robux": 1500}
        old = [shared, exclusive]
        self.assertEqual(self.app.post("/api/loops", json={"name": "legacy", "trades": old}).status_code, 200)
        original = self._get("/api/loops/legacy")
        self.assertEqual(poster_loops.read(original, "trades"), {"rolimons": [shared], "routility": old})

        queues = {"rolimons": [shared], "routility": [exclusive]}
        self.assertEqual(self.app.post("/api/loops", json={"name": "pair", "trade_loops": queues}).status_code, 200)
        self.assertEqual(self._get("/api/loops/pair")["trade_loops"], queues)
        self.assertEqual(self._post({"poster": {"trade_loops": queues}}).status_code, 200)
        bad = {"rolimons": [exclusive], "routility": []}
        self.assertEqual(self._post({"poster": {"trade_loops": bad}}).status_code, 400)
        self.assertEqual(poster_loops.read(self._get("/api/config")["poster"]), queues)

    def test_invalid_routility_cookie_headers_leave_stored_session_intact(self):
        key = "routility_manual_session"
        existing = "session=EXISTING"
        self.assertEqual(self._post({"poster": {key: existing}}).status_code, 200)
        for invalid in ("no-value", "session=first; session=second", "session=bad\r\nInjected: value", {}):
            with self.subTest(value=invalid):
                result = self._post({"poster": {key: invalid, "delay_minutes": 30}})
                self.assertEqual(result.status_code, 400)
                self.assertEqual(self._stored("poster", key), existing)
                self.assertEqual(self._stored("poster", "delay_minutes"), 24)

    def test_masking_does_not_mutate_stored_config(self):
        self._get("/api/config")
        self.assertEqual(core_config.ensure_ready()["poster"]["roblox_cookie"],
                         COOKIE)

    # ---- POST ----
    def test_hold_scope_defaults_off_and_validates_values(self):
        self.assertEqual(self._get("/api/config")["trade_alerts"]["hold_scope"], "off")
        for scope in ("all", "watched", "off"):
            self.assertEqual(self._post({"trade_alerts": {"hold_scope": scope}}).status_code, 200)
            self.assertEqual(self._stored("trade_alerts", "hold_scope"), scope)
        for invalid in ("unknown", [], None):
            self.assertEqual(self._post({"trade_alerts": {"hold_scope": invalid}}).status_code, 400)
        self.assertEqual(self._stored("trade_alerts", "hold_scope"), "off")

    def _post(self, body):
        return self.app.post("/api/config", json=body)

    def _stored(self, section, key):
        return core_config.ensure_ready()[section][key]

    def test_blank_secret_leaves_stored_value(self):
        self.assertTrue(self._post({"poster": {"roli_verification": ""}}).status_code == 200)
        self.assertEqual(self._stored("poster", "roli_verification"), JWT)

    def test_mask_echo_leaves_stored_value(self):
        self._post({"poster": {"roli_verification": srv.MASK},
                    "app": {"webhook_url": srv.MASK}})
        self.assertEqual(self._stored("poster", "roli_verification"), JWT)
        self.assertEqual(self._stored("app", "webhook_url"), HOOK)

    def test_masked_cookie_dict_leaves_stored_value(self):
        self._post({"adurite": {"cookies": {"session": srv.MASK}}})
        self.assertEqual(self._stored("adurite", "cookies"),
                         {"session": "SECRET-SESSION"})

    def test_real_value_updates(self):
        self._post({"poster": {"roli_verification": "NEW-JWT"}})
        self.assertEqual(self._stored("poster", "roli_verification"), "NEW-JWT")

    def test_real_cookie_dict_updates(self):
        self._post({"adurite": {"cookies": {"session": "NEW-SESSION"}}})
        self.assertEqual(self._stored("adurite", "cookies"),
                         {"session": "NEW-SESSION"})

    def test_nonsecret_blank_still_saves(self):
        self._post({"trade_alerts": {"inventory_ids": []}})
        self.assertEqual(self._stored("trade_alerts", "inventory_ids"), [])

    def test_helper_auto_are_explicit_and_independent_of_sessions(self):
        self.assertIs(self._get("/api/config")["adurite"]["helper_auto"], True)
        for value in ("true", 1, None, []):
            self.assertEqual(self._post({"adurite": {"helper_auto": value}}).status_code, 400)
        for state in (True, False):
            self.assertEqual(self._post({"adurite": {"helper_auto": state}}).status_code, 200)
            self.assertIs(self._get("/api/config")["adurite"]["helper_auto"], state)
            self.assertEqual(self._stored("adurite", "cookies"), {"session": "SECRET-SESSION"})

    def test_settings_save_shape_keeps_secrets(self):
        """The real settings payload: blank creds + changed toggles."""
        self._post({"poster": {"roli_verification": "", "player_id": 42,
                               "use_webhook": True, "exclude_hold": False},
                    "app": {"webhook_url": "", "discord_user_id": "9",
                            "debug": True, "ui_mode": True},
                    "adurite": {"cookies": {}}})
        self.assertEqual(self._stored("poster", "roli_verification"), JWT)
        self.assertEqual(self._stored("app", "webhook_url"), HOOK)
        self.assertEqual(self._stored("adurite", "cookies"),
                         {"session": "SECRET-SESSION"})
        self.assertEqual(self._stored("poster", "player_id"), 42)
        self.assertTrue(self._stored("app", "ui_mode"))


    def test_null_clears_shared_webhook_only(self):
        self.assertTrue(self._post({"app": {"webhook_url": None}}).status_code == 200)
        self.assertIsNone(self._stored("app", "webhook_url"))
        # null anywhere else still means "keep stored"
        self._post({"poster": {"roli_verification": "NEW-JWT"}})
        self.assertTrue(self._post({"poster": {"roli_verification": None}}).status_code == 200)
        self.assertEqual(self._stored("poster", "roli_verification"), "NEW-JWT")

    def test_plain_text_post_is_rejected(self):
        # no force=True: a cross-site text/plain POST must not parse as JSON
        r = self.app.post("/api/config", data='{"poster": {}}',
                          content_type="text/plain")
        self.assertEqual(r.status_code, 400)


class TestServiceStart(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_cfgapi_")
        patcher = mock.patch.object(state, "data_dir", lambda: self._tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        seed = mock.patch.object(core_config, "seed_from_originals",
                                 lambda: None)
        seed.start()
        self.addCleanup(seed.stop)
        core_config.ensure_ready(force=True)
        self.app = srv.create_app().test_client()
        from services.registry import registry
        self.svc = registry.get("poster")

    def test_start_reports_already_running(self):
        with mock.patch.object(self.svc, "start", return_value=False), \
             mock.patch.object(self.svc, "is_running", return_value=True):
            r = self.app.post("/api/poster/start")
        self.assertEqual(r.status_code, 409)
        self.assertIn("already running", r.get_json()["error"])

    def test_start_reports_dying_thread(self):
        with mock.patch.object(self.svc, "start", return_value=False), \
             mock.patch.object(self.svc, "is_running", return_value=False):
            r = self.app.post("/api/poster/start")
        self.assertEqual(r.status_code, 409)
        self.assertIn("still stopping", r.get_json()["error"])


class TestLifecycle(unittest.TestCase):
    def test_start_returns_bool(self):
        from services.base import BaseService

        class _Slow(BaseService):
            NAME = "slow"

            def run(self):
                self._stop_event.wait(30)

        svc = _Slow()
        self.assertTrue(svc.start())
        try:
            self.assertFalse(svc.start())
        finally:
            svc.stop()

    def test_stop_clears_activity(self):
        from services.base import BaseService
        svc = BaseService()
        svc._stats["activity"] = "Polling…"
        svc.stop()
        self.assertNotIn("activity", svc._stats)


class TestMaskHelpers(unittest.TestCase):
    def test_is_masked(self):
        self.assertTrue(srv._is_masked(srv.MASK))
        self.assertTrue(srv._is_masked("\u2022\u2022"))
        self.assertFalse(srv._is_masked(""))
        self.assertFalse(srv._is_masked("real"))
        self.assertFalse(srv._is_masked(None))
        self.assertTrue(srv._is_masked({"a": srv.MASK}))
        self.assertFalse(srv._is_masked({"a": srv.MASK, "b": "real"}))
        self.assertFalse(srv._is_masked({}))

    def test_keep_secret_only_for_secret_keys(self):
        self.assertTrue(srv._keep_secret("poster", "roblox_cookie", ""))
        self.assertTrue(srv._keep_secret("poster", "roblox_cookie", None))
        self.assertFalse(srv._keep_secret("poster", "roblox_cookie", "x"))
        self.assertFalse(srv._keep_secret("poster", "player_id", None))
        self.assertFalse(srv._keep_secret("trade_alerts", "inventory_ids", []))
        # explicit null clears the shared webhook (Clear button), nowhere else
        self.assertFalse(srv._keep_secret("app", "webhook_url", None))


if __name__ == "__main__":
    unittest.main()
