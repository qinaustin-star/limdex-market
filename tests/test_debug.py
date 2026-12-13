"""Tests for temporary debug logging (no network, no file writes)."""
import unittest

from adurite_api import find_deals
from core import debug as debug_mod
from core import config as core_config
from services import adurite_deals as deals_mod
from services import trade_alerter as alerts_mod

ON = {"app": {"debug": True}}
OFF = {"app": {"debug": False}}


class TestHelper(unittest.TestCase):
    def test_default_is_off(self):
        self.assertFalse(core_config._DEFAULTS["app"]["debug"])
        self.assertFalse(debug_mod.enabled({}))
        self.assertFalse(debug_mod.enabled(OFF))
        self.assertFalse(debug_mod.enabled("garbage"))

    def test_enabled_when_set(self):
        self.assertTrue(debug_mod.enabled(ON))


class TestDlogOutput(unittest.TestCase):
    def test_important_service_messages_reach_file_output_in_normal_mode(self):
        import io
        from contextlib import redirect_stdout
        service = deals_mod.DealsService()
        output = io.StringIO()
        with redirect_stdout(output):
            service.log("request failed for https://discord.com/api/webhooks/123/secret-token")
        self.assertIn("[INFO][deals]", output.getvalue())
        self.assertIn("request failed", output.getvalue())
        self.assertNotIn("secret-token", output.getvalue())
        self.assertIn("request failed", service.log_tail()[0])

    def test_api_normal_actions_and_debug_reads_are_separate(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from webui.server import create_app
        app = create_app()
        app.add_url_rule('/probe', 'probe', lambda: {'ok':True}, methods=['GET','POST'])
        client = app.test_client()
        with patch.object(core_config, 'ensure_ready', return_value=OFF):
            output = io.StringIO()
            with redirect_stdout(output):
                client.get('/probe?token=do-not-log')
            self.assertEqual(output.getvalue(), '')
            with redirect_stdout(output):
                client.post('/probe', json={'token':'do-not-log'})
            self.assertIn('POST /probe -> 200', output.getvalue())
            self.assertNotIn('do-not-log', output.getvalue())
        with patch.object(core_config, 'ensure_ready', return_value=ON):
            output = io.StringIO()
            with redirect_stdout(output):
                client.get('/probe?token=do-not-log')
            self.assertIn('[DEBUG][api]', output.getvalue())
            self.assertNotIn('do-not-log', output.getvalue())

    def test_prints_when_on(self):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            debug_mod.dlog("poster", "hello", ON)
        out = buf.getvalue()
        self.assertIn("[DEBUG][poster]", out)
        self.assertIn("hello", out)

    def test_silent_when_off(self):
        import io
        from contextlib import redirect_stdout
        for cfg in (OFF, {}, None.__class__ and {"app": {}}, "garbage"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                debug_mod.dlog("poster", "hello", cfg)
            self.assertEqual(buf.getvalue(), "")


class TestServiceDlog(unittest.TestCase):
    def test_base_dlog_respects_flag(self):
        import io
        from contextlib import redirect_stdout
        svc = deals_mod.DealsService()
        buf = io.StringIO()
        with redirect_stdout(buf):
            svc.dlog("quiet please")
        self.assertEqual(buf.getvalue(), "")
        svc._debug_cfg = ON
        buf = io.StringIO()
        with redirect_stdout(buf):
            svc.dlog("loud please")
        self.assertIn("[DEBUG][deals]", buf.getvalue())

    def test_find_deals_reports_rejects(self):
        valued = {"101": {"name": "Target", "value": 1000, "rap": 900,
                          "sniped": False}}
        lines = []
        out = find_deals(
            [{"limited_id": 101, "numeric_price": 99, "seller_name": "s",
              "stripe": True},
             {"limited_id": 999, "numeric_price": 1, "seller_name": "s",
              "stripe": True}],
            valued, 10.0, {"stripe": True}, log=lines.append)
        self.assertEqual(out, [])
        self.assertEqual(len(lines), 2)
        self.assertTrue(any("rate" in line for line in lines))
        self.assertTrue(any("untracked" in line for line in lines))

    def test_alerts_handle_emits_skip_reason(self):
        import io
        from contextlib import redirect_stdout
        svc = alerts_mod.TradeAlertsService()
        svc._debug_cfg = ON
        trade = {"id": 7, "timestamp": 1, "player_id": 42,
                 "player_name": "Trader",
                 "offer_items": [{"id": 1, "name": "Junk", "value": 1,
                                  "rap": 1, "is_tag": False}],
                 "offer_value": 1, "offer_rap": 1, "offer_robux": 0,
                 "request_items": [{"id": 2, "name": "Rich", "value": 999999,
                                    "rap": 999999, "is_tag": False}],
                 "request_value": 999999, "request_rap": 999999,
                 "request_tags": []}
        ctx = {"webhook": "", "user_id": "", "min_profit": 10,
               "avoid_projected": False, "require_all": False,
               "inventory": {"999"}, "wanted": set()}
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertFalse(svc._handle_trade(trade, ctx))
        self.assertIn("[DEBUG][alerts]", buf.getvalue())


class TestAlerterCtx(unittest.TestCase):
    def test_build_ctx_reads_everything_live(self):
        svc = alerts_mod.TradeAlertsService()
        ctx = svc._build_ctx(
            {"min_profit_percent": 5, "avoid_projected_offers": False,
             "require_all_requested": True, "inventory_ids": [101],
             "wanted_ids": ["202"]},
            {"app": {"webhook_url": "hook", "discord_user_id": "7"}})
        self.assertEqual(ctx["min_profit"], float("-inf"))
        self.assertFalse(ctx["avoid_projected"])
        self.assertTrue(ctx["require_all"])
        self.assertEqual(ctx["inventory"], {"101": 1})
        self.assertEqual(ctx["wanted"], {"202"})
        self.assertNotIn("webhook", ctx)
        self.assertEqual(ctx["user_id"], "7")


if __name__ == "__main__":
    unittest.main()
