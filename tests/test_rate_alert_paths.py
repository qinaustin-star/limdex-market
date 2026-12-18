"""Alert cooldowns and uncertain delivery, without network or application data."""
import unittest
from types import SimpleNamespace
from unittest import mock
from core import rate_limits as rate, discord_bot
from services import trade_alerter as ta
from tests.test_poster_alert_boundaries import _trade, _ctx, _page


class AlertRateTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.svc = ta.TradeAlertsService()
        self.addCleanup(mock.patch.stopall)
        mock.patch("core.config.ensure_ready", return_value={"app": {}}).start()
        mock.patch.dict(rate._deadlines, {}, clear=True).start()
        mock.patch.object(rate, "time", SimpleNamespace(
            monotonic=lambda: self.now, time=lambda: 1800000000)).start()
        mock.patch.object(ta, "time", SimpleNamespace(
            monotonic=lambda: self.now, time=lambda: 1800000000, sleep=self.advance)).start()
        self.calls = []
        self.svc.sleep = self.advance

    def advance(self, delay):
        self.now += delay

    def test_scrape_waits_advertised_delay_then_resumes_normally(self):
        responses = iter([
            SimpleNamespace(status_code=429, headers={"Retry-After": "120"}, text="limited"),
            SimpleNamespace(status_code=200, headers={}, text=_page([])),
        ])
        def get(*args, **kwargs):
            self.calls.append(self.now)
            return next(responses)
        with mock.patch.object(self.svc, "_http", return_value=SimpleNamespace(get=get, close=lambda: None)):
            with self.assertRaises(ta.ScrapeError):
                self.svc.scrape()
            self.svc.scrape()
        self.assertEqual(self.calls, [100, 220])

    def test_challenge_http_200_is_not_parsed_as_valid_trade_data(self):
        response = SimpleNamespace(status_code=200, headers={"cf-mitigated": "challenge"}, text=_page())
        with mock.patch.object(self.svc, "_http", return_value=SimpleNamespace(get=lambda *a, **k: response, close=lambda: None)):
            with self.assertRaisesRegex(ta.ScrapeError, "blocked"):
                self.svc.scrape()

    def test_unknown_alert_is_quarantined_without_claiming_delivery(self):
        with mock.patch.object(ta, "send_trade_alert", side_effect=
                               discord_bot.DeliveryUnknown("unknown")) as send:
            self.assertFalse(self.svc._handle_trade(_trade(), _ctx()))
            self.assertFalse(self.svc._handle_trade(_trade(), _ctx()))
            self.assertEqual(send.call_count, 1)
        self.assertNotIn(ta.get_trade_signature(_trade()), self.svc.processed_ads)
        self.assertTrue(any("restart" in line.lower() for line in self.svc.log_tail()))

    def test_long_alert_rejection_wait_is_cancellable_and_never_clipped(self):
        def wait_and_stop(delay):
            self.calls.append(delay)
            self.svc.stop()
        self.svc.sleep = wait_and_stop
        with mock.patch.object(ta, "render_trade_card", return_value=b"png"), \
             mock.patch.object(discord_bot, "post", return_value=(False, 429, 9000)) as post:
            self.assertFalse(ta.send_trade_alert("", "", _trade(), {}, set(), set(),
                False, 0, False, "synthetic", "1", service=self.svc))
            self.assertEqual(self.calls, [9000])
            self.assertEqual(post.call_count, 1)

    def test_unverified_rolimons_api_reset_is_not_a_relative_epoch_wait(self):
        response = SimpleNamespace(status_code=429, headers={
            "x-ratelimit-reset": "1800009999"})
        with mock.patch.object(self.svc, "_http", return_value=SimpleNamespace(get=lambda *a, **k: response, close=lambda: None)):
            with self.assertRaises(Exception):
                self.svc._hold_get("https://api.rolimons.com/players/v1/playerassets/7")
        self.assertEqual(self.svc._hold_rates["rolimons"]["until"], 160)
