"""Stop/RAP/scrape-health boundary tests for the poster and alerter."""
import json
import os
import socket
import tempfile
import threading
import unittest
from collections import Counter
from unittest import mock

import requests

from services import trade_alerter as ta, ad_poster as ap
from services.base import BaseService


def _block_net(self):
    for p in (mock.patch.object(requests.sessions.Session, "request",
                                side_effect=AssertionError("network")),
              mock.patch.object(socket.socket, "connect",
                                side_effect=AssertionError("network")),
              mock.patch("core.config.ensure_ready",
                         return_value={"app": {}})):
        p.start()
        self.addCleanup(p.stop)


def _item(name="Item", value=1000, rap=900, iid=1, tag=False):
    return {"name": name, "value": value, "rap": rap, "id": iid,
            "is_tag": tag, "is_projected": False}


def _trade():
    return {"id": 1, "timestamp": 0, "player_id": 1, "player_name": "P",
            "offer_items": [_item("A", 2000, 1500, 1)],
            "request_items": [_item("B", 1000, 900, 2)],
            "offer_robux": 0, "offer_value": 2000, "offer_rap": 1500,
            "request_value": 1000, "request_rap": 900, "request_tags": [],
            "requesting_adds": False}


def _ctx(**kw):
    c = {"bot_token": "t", "bot_channel": "c", "user_id": "u7",
         "ping_wanted": True, "ping_generic": True, "min_profit": 10,
         "avoid_projected": True, "require_all": False,
         "include_requesting_adds": True, "max_side_ratio": 0,
         "inventory": {"2"}, "wanted": set(), "filters": {}}
    c.update(kw)
    return c


CATALOG = {"1": ["A", "", 1500, 2000], "2": ["B", "", 900, 1000],
           "101": ["C", "", 500, 1000], "102": ["D", "", 900, 1000]}
GOOD_ADS = [[1, 0, 7, "P", {"items": [101]}, {"items": [102], "tags": []}]]
GOOD_DETAILS = {"101": ["C", "", 500, 1000, None, None], "102": ["D", "", 900, 1000, None, None]}


def _page(ads=GOOD_ADS, details=GOOD_DETAILS):
    return ("<script>var trade_ads = %s; var item_details = %s;</script>"
            % (json.dumps(ads), json.dumps(details)))


class TestSendBoundary(unittest.TestCase):
    def setUp(self):
        _block_net(self)

    def test_admit_then_release(self):
        svc = BaseService()
        with svc._send_boundary() as admitted:
            self.assertTrue(admitted)
            self.assertTrue(svc._send_in_flight)
        self.assertFalse(svc._send_in_flight)

    def test_denied_after_stop(self):
        svc = BaseService()
        svc.stop()
        with svc._send_boundary() as admitted:
            self.assertFalse(admitted)
        self.assertFalse(svc._send_in_flight)

    def test_flag_cleared_on_exception(self):
        svc = BaseService()
        with self.assertRaises(RuntimeError):
            with svc._send_boundary() as admitted:
                self.assertTrue(admitted)
                raise RuntimeError("boom")
        self.assertFalse(svc._send_in_flight)

    def test_stop_during_flight_reports_in_flight(self):
        svc = BaseService()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(entered.set)
        self.addCleanup(release.set)

        def hold():
            with svc._send_boundary():
                entered.set()
                release.wait(10)

        t = threading.Thread(target=hold, daemon=True)
        t.start()
        self.assertTrue(entered.wait(5))
        svc.stop()
        self.assertTrue(svc._send_in_flight)
        self.assertIn("request already in flight",
                      "\n".join(svc.log_tail()))
        self.assertTrue(svc.status()["request_in_flight"])
        release.set()
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertFalse(svc._send_in_flight)

    def test_status_stopping_only_while_running(self):
        svc = BaseService()
        self.assertEqual(svc.status()["phase"], "stopped")
        self.assertFalse(svc.status()["request_in_flight"])
        svc.stop()
        self.assertEqual(svc.status()["phase"], "stopped")
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(entered.set)
        self.addCleanup(release.set)
        svc.run = lambda: (entered.set(), release.wait(10))
        self.assertTrue(svc.start())
        self.assertTrue(entered.wait(5))
        self.assertEqual(svc.status()["phase"], "running")
        svc.stop()
        self.assertEqual(svc.status()["phase"], "stopping")
        release.set()
        svc._thread.join(10)
        self.assertFalse(svc.is_running())


class TestOfferRapFailClosed(unittest.TestCase):
    def setUp(self):
        _block_net(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, fn in (("_daily_path", "poster_daily.json"),
                         ("_state_path", "poster_state.json")):
            p = mock.patch.object(
                ap, name,
                return_value=os.path.join(self.tmp.name, fn))
            p.start()
            self.addCleanup(p.stop)

    def _post_one(self, offering, robux, catalog):
        svc = ap.AdPosterService()
        entry = {"kind": "custom", "offering": offering,
                 "offer_robux": robux, "asking_ids": [], "asking_tags": []}
        copies = [{"asset_id": str(a), "name": "x", "is_on_hold": False}
                  for a in offering]
        with mock.patch("core.inventory.fetch_collectibles",
                        return_value=copies), \
             mock.patch.object(svc, "_cfg",
                               return_value={"trade_loop": [entry]}), \
             mock.patch.object(ap, "post_trade_ad",
                               return_value=(True, "ok")) as post, \
             mock.patch("core.config.ensure_ready",
                        return_value={"app": {}}):
            out = svc._post_one(entry, {"exclude_hold": True}, 7,
                                "roli", "cookie", catalog)
        return out, post

    def test_nonpositive_and_nonfinite_rap_no_post(self):
        for rap in (0, -50, float("nan"), float("inf"), float("-inf")):
            catalog = {"1": ["A", "", rap, 1000]}
            out, post = self._post_one([1], 10, catalog)
            self.assertEqual(out, "skip", rap)
            post.assert_not_called()
            self.assertIsNone(ap._offer_rap([1], catalog), rap)

    def test_rap_total_overflow_no_post(self):
        catalog = {"1": ["A", "", 1e308, 1000], "2": ["B", "", 1e308, 1000]}
        self.assertIsNone(ap._offer_rap([1, 2], catalog))
        out, post = self._post_one([1, 2], 10, catalog)
        self.assertEqual(out, "skip")
        post.assert_not_called()

    def test_zero_robux_unknown_rap_posts(self):
        out, post = self._post_one([999], 0, CATALOG)
        self.assertEqual(out, "posted")
        post.assert_called_once()

    def test_positive_robux_unknown_rap_no_post(self):
        out, post = self._post_one([999], 999999, CATALOG)
        self.assertEqual(out, "skip")
        post.assert_not_called()


class TestPosterStopBoundary(unittest.TestCase):
    ENTRY = {"kind": "custom", "offering": [1], "offer_robux": 0,
             "asking_ids": [2], "asking_tags": []}

    def setUp(self):
        _block_net(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, fn in (("_daily_path", "poster_daily.json"),
                         ("_state_path", "poster_state.json")):
            p = mock.patch.object(
                ap, name,
                return_value=os.path.join(self.tmp.name, fn))
            p.start()
            self.addCleanup(p.stop)

    def test_stop_before_inventory_no_fetch(self):
        svc = ap.AdPosterService()
        svc.stop()
        with mock.patch("core.inventory.fetch_collectibles") as fetch, \
             mock.patch.object(ap, "post_trade_ad") as post:
            out = svc._post_one(dict(self.ENTRY), {"exclude_hold": True},
                                7, "roli", "cookie", CATALOG)
        self.assertEqual(out, "skip")
        fetch.assert_not_called()
        post.assert_not_called()

    def test_stop_during_inventory_no_createad(self):
        svc = ap.AdPosterService()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(entered.set)
        self.addCleanup(release.set)
        out = []

        def fake_fetch(pid, cookie):
            entered.set()
            release.wait(10)
            return [{"asset_id": "1", "name": "A", "is_on_hold": False}]

        with mock.patch("core.inventory.fetch_collectibles",
                        side_effect=fake_fetch), \
             mock.patch.object(svc, "_cfg",
                               return_value={"trade_loop": [dict(self.ENTRY)]}), \
             mock.patch.object(ap, "post_trade_ad") as post:
            t = threading.Thread(
                target=lambda: out.append(
                    svc._post_one(dict(self.ENTRY), {"exclude_hold": True},
                                  7, "roli", "cookie", CATALOG)),
                daemon=True)
            t.start()
            self.assertTrue(entered.wait(5))
            svc.stop()
            release.set()
            t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(out, ["skip"])
        post.assert_not_called()
        self.assertIn("stopped", "\n".join(svc.log_tail()))

    def test_stop_during_createad_in_flight_once_no_notify(self):
        svc = ap.AdPosterService()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(entered.set)
        self.addCleanup(release.set)
        posted = []

        def fake_post(trade, pid, roli):
            entered.set()
            release.wait(10)
            posted.append(trade)
            return True, "ok"

        def fake_run():
            svc._post_one(dict(self.ENTRY), {"exclude_hold": True}, 7,
                          "roli", "cookie", CATALOG)
            svc._stop_event.wait(10)

        with mock.patch("core.inventory.fetch_collectibles",
                        return_value=[{"asset_id": "1", "name": "A",
                                       "is_on_hold": False}]), \
             mock.patch.object(svc, "_cfg",
                               return_value={"trade_loop": [dict(self.ENTRY)]}), \
             mock.patch.object(ap, "post_trade_ad",
                               side_effect=fake_post), \
             mock.patch("core.config.ensure_ready",
                        return_value={"app": {"bot_token": "t",
                                              "bot_channel_id": "c"}}), \
             mock.patch("core.discord_bot.post") as dpost:
            svc.run = fake_run
            self.assertTrue(svc.start())
            self.assertTrue(entered.wait(5))
            svc.stop()
            st = svc.status()
            self.assertTrue(st["running"])
            self.assertEqual(st["phase"], "stopping")
            self.assertTrue(st["request_in_flight"])
            self.assertFalse(svc.start())
            release.set()
            svc._thread.join(10)
        self.assertFalse(svc.is_running())
        self.assertEqual(len(posted), 1)
        self.assertEqual(svc._stats.get("posted"), 1)
        dpost.assert_not_called()
        self.assertFalse(svc._send_in_flight)

    def test_stopped_send_to_discord_no_render(self):
        svc = ap.AdPosterService()
        svc.stop()
        with mock.patch("services.trade_alerter.render_trade_card") as render, \
             mock.patch("core.discord_bot.post") as post:
            out = ap.send_to_discord(
                "", {"name": "T", "offering": [1], "asking_ids": [2],
                     "asking_tags": [], "offer_robux": 0},
                catalog=CATALOG, bot_token="t", bot_channel="c",
                service=svc)
        self.assertFalse(out)
        render.assert_not_called()
        post.assert_not_called()

    def test_stop_during_poster_card_render_no_post(self):
        svc = ap.AdPosterService()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(entered.set)
        self.addCleanup(release.set)
        out = []

        def fake_render(*a, **k):
            entered.set()
            release.wait(10)
            return b"png"

        with mock.patch("services.trade_alerter.render_trade_card",
                        side_effect=fake_render), \
             mock.patch("core.discord_bot.post") as post:
            t = threading.Thread(target=lambda: out.append(ap.send_to_discord(
                "", {"name": "T", "offering": [1], "asking_ids": [2],
                     "asking_tags": [], "offer_robux": 0},
                catalog=CATALOG, bot_token="t", bot_channel="c",
                service=svc)), daemon=True)
            t.start()
            self.assertTrue(entered.wait(5))
            svc.stop()
            release.set()
            t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(out, [False])
        post.assert_not_called()


class TestAlertStopBoundary(unittest.TestCase):
    def setUp(self):
        _block_net(self)
        self.trade = _trade()
        self.analysis = ta.analyze_trade(self.trade, 10)

    def _send(self, svc):
        return ta.send_trade_alert("", "u7", self.trade, self.analysis,
                                   set(), set(), False, 10, True,
                                   "t", "c", service=svc)

    def test_stopped_service_no_render_no_post(self):
        svc = ta.TradeAlertsService()
        svc.stop()
        with mock.patch.object(ta, "render_trade_card") as render, \
             mock.patch("core.discord_bot.post") as post:
            self.assertFalse(self._send(svc))
        render.assert_not_called()
        post.assert_not_called()

    def test_stop_during_render_no_post(self):
        svc = ta.TradeAlertsService()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(entered.set)
        self.addCleanup(release.set)
        out = []

        def fake_render(*a, **k):
            entered.set()
            release.wait(10)
            return b"png"

        with mock.patch.object(ta, "render_trade_card",
                               side_effect=fake_render), \
             mock.patch("core.discord_bot.post") as post:
            t = threading.Thread(target=lambda: out.append(self._send(svc)),
                                 daemon=True)
            t.start()
            self.assertTrue(entered.wait(5))
            svc.stop()
            release.set()
            t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(out, [False])
        post.assert_not_called()

    def test_stop_during_429_wait_no_retry(self):
        svc = ta.TradeAlertsService()
        entered_wait = threading.Event()
        self.addCleanup(entered_wait.set)
        self.addCleanup(svc._stop_event.set)
        calls = []
        out = []
        orig_sleep = svc.sleep

        def wait_wrapper(s):
            entered_wait.set()
            orig_sleep(s)

        def fake_post(*a, **k):
            calls.append(1)
            return False, 429, 30.0

        with mock.patch.object(ta, "render_trade_card",
                               return_value=b"png"), \
             mock.patch("core.discord_bot.post", side_effect=fake_post), \
             mock.patch.object(svc, "sleep", side_effect=wait_wrapper):
            t = threading.Thread(target=lambda: out.append(self._send(svc)),
                                 daemon=True)
            t.start()
            self.assertTrue(entered_wait.wait(5))
            svc.stop()
            t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(calls), 1)
        self.assertEqual(out, [False])

    def test_service_retry_honors_full_server_wait(self):
        svc = ta.TradeAlertsService()
        seq = iter([(False, 429, 9000.0), (True, 200, 0)])
        with mock.patch.object(ta, "render_trade_card",
                               return_value=b"png"), \
             mock.patch("core.discord_bot.post",
                        side_effect=lambda *a, **k: next(seq)) as post, \
             mock.patch.object(svc, "sleep") as sleep:
            ok = self._send(svc)
        self.assertTrue(ok)
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(9000)

    def test_standalone_retry_unchanged(self):
        seq = iter([(False, 429, 0.5), (True, 200, 0)])
        with mock.patch.object(ta, "render_trade_card",
                               return_value=b"png"), \
             mock.patch("core.discord_bot.post",
                        side_effect=lambda *a, **k: next(seq)) as post, \
             mock.patch.object(ta.time, "sleep") as sleep:
            ok = ta.send_trade_alert("", "u7", self.trade, self.analysis,
                                     set(), set(), False, 10, True, "t", "c")
        self.assertTrue(ok)
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(0.5)


class TestHandleTradeStop(unittest.TestCase):
    def setUp(self):
        _block_net(self)
        self.trade = _trade()

    def test_stopped_early_skip(self):
        svc = ta.TradeAlertsService()
        svc.stop()
        skips = Counter()
        with mock.patch.object(ta, "send_trade_alert") as send:
            self.assertFalse(svc._handle_trade(self.trade, _ctx(), skips))
        self.assertEqual(skips["stopped"], 1)
        send.assert_not_called()

    def test_cancelled_send_logs_stopped_not_creds(self):
        svc = ta.TradeAlertsService()

        def fake_post(*a, **k):
            svc.stop()
            return False, 429, 30.0

        skips = Counter()
        with mock.patch.object(ta, "render_trade_card",
                               return_value=b"png"), \
             mock.patch("core.discord_bot.post", side_effect=fake_post):
            self.assertFalse(svc._handle_trade(self.trade, _ctx(), skips))
        self.assertEqual(skips["stopped"], 1)
        self.assertIsNone(svc._stats.get("errors"))
        self.assertNotIn(ta.get_trade_signature(self.trade),
                         svc.processed_ads)
        log = "\n".join(svc.log_tail())
        self.assertIn("stopped", log)
        self.assertNotIn("missing bot credentials", log)

    def test_stop_during_admitted_send_still_remembers(self):
        svc = ta.TradeAlertsService()

        def fake_post(*a, **k):
            svc.stop()
            return True, 200, 0

        with mock.patch.object(ta, "render_trade_card",
                               return_value=b"png"), \
             mock.patch("core.discord_bot.post", side_effect=fake_post):
            self.assertTrue(svc._handle_trade(self.trade, _ctx(), Counter()))
        self.assertIn(ta.get_trade_signature(self.trade), svc.processed_ads)

    def test_run_stops_between_records_no_summary(self):
        svc = ta.TradeAlertsService()
        calls = []

        def fake_handle(trade, ctx, skips=None):
            calls.append(trade["id"])
            svc.stop()
            return False

        with mock.patch.object(svc, "_cfg", return_value={}), \
             mock.patch("core.config.ensure_ready", return_value={"app": {}}), \
             mock.patch.object(svc, "scrape",
                               return_value=[_trade(), dict(_trade(), id=2)]), \
             mock.patch.object(svc, "_handle_trade",
                               side_effect=fake_handle):
            svc.run()
        self.assertEqual(calls, [1])
        self.assertNotIn("scan complete", "\n".join(svc.log_tail()))


class TestScrapeHealth(unittest.TestCase):
    def setUp(self):
        _block_net(self)
        from core import rate_limits
        patch = mock.patch.dict(rate_limits._deadlines, {}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        from types import SimpleNamespace
        self.clock = 100.0
        clock_patch = mock.patch.object(rate_limits, "time", SimpleNamespace(
            monotonic=lambda: self.clock, time=lambda: 1800000000))
        clock_patch.start()
        self.addCleanup(clock_patch.stop)
        self.svc = ta.TradeAlertsService()
        self.svc.sleep = lambda seconds: setattr(self, "clock", self.clock + seconds)

    def _resp(self, status=200, text="", headers=None):
        r = mock.Mock()
        r.status_code = status
        r.text = text
        r.headers = headers or {}
        return r

    def _scrape(self, text=None, status=200, exc=None, headers=None):
        sess = mock.Mock()
        if exc is not None:
            sess.get.side_effect = exc
        else:
            sess.get.return_value = self._resp(status, text or "", headers)
        with mock.patch.object(self.svc, "_http", return_value=sess):
            return self.svc.scrape()

    def test_403_blocked(self):
        with self.assertRaises(ta.ScrapeError) as cm:
            self._scrape(status=403)
        self.assertEqual(cm.exception.stage, "blocked")
        self.assertEqual(self.svc._stats["last_http_status"], 403)
        self.assertNotIn("last_fetch_at", self.svc._stats)

    def test_429_keeps_retry_after_hint(self):
        with self.assertRaises(ta.ScrapeError) as cm:
            self._scrape(status=429, headers={"Retry-After": "12.5"})
        self.assertEqual(cm.exception.stage, "http")
        self.assertEqual(self.svc._stats["last_http_status"], 429)
        self.assertEqual(self.svc._stats["retry_after"], 12.5)

    def test_500_http_failure(self):
        with self.assertRaises(ta.ScrapeError) as cm:
            self._scrape(status=500)
        self.assertEqual(cm.exception.stage, "http")
        self.assertEqual(self.svc._stats["last_http_status"], 500)

    def test_timeout_is_fetch_failure(self):
        with self.assertRaises(ta.ScrapeError) as cm:
            self._scrape(exc=requests.Timeout("slow"))
        self.assertEqual(cm.exception.stage, "fetch")
        self.assertNotIn("last_http_status", self.svc._stats)

    def test_missing_variables_extraction(self):
        with self.assertRaises(ta.ScrapeError) as cm:
            self._scrape("<html>no variables here</html>")
        self.assertEqual(cm.exception.stage, "extraction")

    def test_bad_json_extraction(self):
        with self.assertRaises(ta.ScrapeError) as cm:
            self._scrape("<script>var trade_ads = [{oops];</script>")
        self.assertEqual(cm.exception.stage, "extraction")

    def test_missing_details_extraction(self):
        with self.assertRaises(ta.ScrapeError) as cm:
            self._scrape("<script>var trade_ads = [];</script>")
        self.assertEqual(cm.exception.stage, "extraction")

    def test_wrong_container_schema(self):
        with self.assertRaises(ta.ScrapeError) as cm:
            self._scrape("<script>var trade_ads = {\"a\": 1}; "
                         "var item_details = {};</script>")
        self.assertEqual(cm.exception.stage, "schema")

    def test_details_wrong_container_schema(self):
        with self.assertRaises(ta.ScrapeError) as cm:
            self._scrape("<script>var trade_ads = []; "
                         "var item_details = [1];</script>")
        self.assertEqual(cm.exception.stage, "schema")

    def test_all_malformed_schema_failure(self):
        with self.assertRaises(ta.ScrapeError) as cm:
            self._scrape(_page(ads=[[1], [2]]))
        self.assertEqual(cm.exception.stage, "schema")

    def test_nonempty_ads_empty_details_fails(self):
        with self.assertRaises(ta.ScrapeError) as cm:
            self._scrape(_page(ads=GOOD_ADS, details={}))
        self.assertEqual(cm.exception.stage, "extraction")

    def test_empty_trade_ads_not_filled_by_fallback(self):
        text = ("<script>var trade_ads = []; var trade_ads_full = %s; "
                "var item_details = %s;</script>"
                % (json.dumps(GOOD_ADS), json.dumps(GOOD_DETAILS)))
        self.assertEqual(self._scrape(text), [])
        self.assertEqual(self.svc._stats["scan_state"], "empty")
        self.assertIn("last_parse_at", self.svc._stats)

    def test_valid_empty_page(self):
        self.assertEqual(self._scrape(_page(ads=[], details={})), [])
        self.assertEqual(self.svc._stats["scan_state"], "empty")
        self.assertIn("last_parse_at", self.svc._stats)

    def test_valid_parse_malformed_count(self):
        trades = self._scrape(_page(ads=GOOD_ADS + [[1]]))
        self.assertEqual(len(trades), 1)
        self.assertEqual(self.svc._stats["scan_state"], "parsed")
        self.assertEqual(self.svc._stats["malformed"], 1)
        self.assertIn("last_parse_at", self.svc._stats)
        self.assertIn("last_fetch_at", self.svc._stats)

    def test_failure_preserves_heartbeat_success_clears(self):
        self._scrape(_page())
        first_parse = self.svc._stats["last_parse_at"]
        with self.assertRaises(ta.ScrapeError):
            self._scrape(status=500)
        self.assertEqual(self.svc._stats["last_parse_at"], first_parse)
        self.svc._stats["last_failure_stage"] = "blocked"
        self.assertEqual(len(self._scrape(_page())), 1)
        self.assertNotIn("last_failure_stage", self.svc._stats)
        self.assertGreaterEqual(self.svc._stats["last_parse_at"], first_parse)

    def test_per_attempt_fields_cleared_on_next_scrape(self):
        self._scrape(_page(ads=GOOD_ADS + [[1]]))
        first_parse = self.svc._stats["last_parse_at"]
        self.assertEqual(self.svc._stats["malformed"], 1)
        with self.assertRaises(ta.ScrapeError):
            self._scrape(status=429, headers={"Retry-After": "5"})
        self.assertEqual(self.svc._stats["last_http_status"], 429)
        self.assertEqual(self.svc._stats["retry_after"], 5)
        with self.assertRaises(ta.ScrapeError) as cm:
            self._scrape(exc=requests.Timeout("slow"))
        self.assertEqual(cm.exception.stage, "fetch")
        self.assertNotIn("last_http_status", self.svc._stats)
        self.assertNotIn("retry_after", self.svc._stats)
        self.assertNotIn("malformed", self.svc._stats)
        self.assertEqual(self.svc._stats["last_parse_at"], first_parse)


class TestScanSummaries(unittest.TestCase):
    def setUp(self):
        _block_net(self)

    def _run_once(self, svc, sess_get=None, scrape=None, handle=None, on_wait=None):
        def stop_after_wait(seconds):
            if on_wait:
                on_wait(seconds)
            svc._stop_event.set()

        sleep_patch = mock.patch.object(svc, "sleep", side_effect=stop_after_wait)
        patches = [mock.patch.object(svc, "_cfg", return_value={}),
                   mock.patch("core.config.ensure_ready",
                              return_value={"app": {}}),
                   sleep_patch]
        if scrape is not None:
            patches.append(mock.patch.object(svc, "scrape",
                                             side_effect=scrape))
        elif sess_get is not None:
            sess = mock.Mock()
            sess.get.side_effect = sess_get
            patches.append(mock.patch.object(svc, "_http",
                                             return_value=sess))
        if handle is not None:
            patches.append(mock.patch.object(svc, "_handle_trade",
                                             side_effect=handle))
        started = [p.start() for p in patches]
        for p in patches:
            self.addCleanup(p.stop)
        svc.run()
        return started[2]

    def test_scrape_failure_counts_once_no_fake_summary(self):
        svc = ta.TradeAlertsService()

        def boom():
            svc.stop()
            raise ta.ScrapeError("blocked", "Cloudflare 403")

        sleep_mock = self._run_once(svc, scrape=boom)
        sleep_mock.assert_called_once_with(ta.ALERT_INTERVAL)
        self.assertEqual(svc._stats["errors"], 1)
        self.assertEqual(svc._stats["scrape_errors"], 1)
        self.assertEqual(svc._stats["scan_state"], "failed")
        self.assertEqual(svc._stats["last_failure_stage"], "blocked")
        self.assertEqual(svc._stats["activity"],
                         "Scan failed: Cloudflare 403")
        log = "\n".join(svc.log_tail())
        self.assertIn("scan failed", log)
        self.assertNotIn("scan complete", log)
        self.assertNotIn("no matching", log)

    def test_empty_scan_summary(self):
        svc = ta.TradeAlertsService()
        r = mock.Mock(status_code=200,
                      text=_page(ads=[], details={}), headers={})
        now = 1_700_000_000
        with mock.patch.object(ta.time, "time", return_value=now):
            self._run_once(
                svc, sess_get=lambda *a, **k: r,
                on_wait=lambda seconds: self.assertEqual(svc.status()["next_scan_at"], now + seconds),
            )
        self.assertNotIn("next_scan_at", svc.status())
        self.assertEqual(svc._stats["scan_state"], "empty")
        self.assertNotIn("scan complete - no trade ads",
                      "\n".join(svc.log_tail()))

    def test_no_match_summary(self):
        svc = ta.TradeAlertsService()
        r = mock.Mock(status_code=200, text=_page(), headers={})
        self._run_once(svc, sess_get=lambda *a, **k: r)
        self.assertEqual(svc._stats["scan_state"], "no_match")
        self.assertNotIn("scan complete - no matching good deals",
                      "\n".join(svc.log_tail()))

    def test_match_summary(self):
        svc = ta.TradeAlertsService()
        r = mock.Mock(status_code=200, text=_page(), headers={})
        self._run_once(svc, sess_get=lambda *a, **k: r,
                       handle=lambda *a, **k: True)
        self.assertEqual(svc._stats["scan_state"], "matches")
        self.assertEqual(svc._stats["alerts"], 1)
        self.assertIn("scan complete - 1 new match(es)",
                      "\n".join(svc.log_tail()))


if __name__ == "__main__":
    unittest.main()
