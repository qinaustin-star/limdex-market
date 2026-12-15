"""Adurite access errors and field summaries with synthetic responses only."""
import unittest
from unittest.mock import Mock, patch

import adurite_api as api
from services.adurite_deals import DealsService


class AccessTests(unittest.TestCase):
    def test_denied_response_never_loops_or_copies_private_error_text(self):
        for status, headers, label in (
            (403, {"server": "cloudflare", "content-type": "text/html; charset=utf-8"}, "Cloudflare"),
            (403, {"cf-mitigated": "challenge"}, "Cloudflare"),
            (403, {"server": "cloudflare", "content-type": "application/json"}, "Adurite denied"),
            (401, {}, "Adurite denied"),
        ):
            with self.subTest(status=status, headers=headers):
                response = Mock(status_code=status, ok=False, headers=headers,
                                text="cf-error-details PRIVATE_MESSAGE")
                get, wait = Mock(return_value=response), Mock()
                with self.assertRaises(api.MarketAccessDenied) as error:
                    api.fetch_market(fetcher=get, sleep=wait)
                self.assertIn(label, str(error.exception))
                self.assertIn(str(status), str(error.exception))
                self.assertNotIn("PRIVATE_MESSAGE", str(error.exception))
                get.assert_called_once()
                wait.assert_not_called()
                response.json.assert_not_called()

    def test_stops_on_denial_then_clears_error_on_explicit_restart(self):
        svc = DealsService()
        failure = api.MarketAccessDenied("Adurite denied access (403).")
        listing = {"limited_id": 101, "uaid": "987654321234", "show_uaid": True}
        with patch("core.config.ensure_ready", return_value={"adurite": {}}), \
             patch("services.adurite_deals.fetch_valued_items", return_value={}), \
             patch("services.adurite_deals.fetch_market", side_effect=[
                 failure, ([], 0), ([listing], 0), ([listing], 0)]) as fetch, \
             patch.object(svc, "sleep") as wait:
            svc.run()
            self.assertEqual(fetch.call_count, 1)
            wait.assert_not_called()
            self.assertEqual(svc.status()["last_error"], str(failure))
            self.assertEqual(svc.status()["errors"], 1)
            wait.side_effect = lambda seconds: svc.stop() if fetch.call_count >= 4 else None
            svc.run()
        self.assertNotIn("last_error", svc.status())
        lines = [line for line in svc.log_tail() if "UAID fields:" in line]
        self.assertEqual(len(lines), 1)
        self.assertIn("recognized public=1/1", lines[0])
        self.assertNotIn(listing["uaid"], str(svc.log_tail()))

    def test_summarizes_only_uaid_field_shapes_from_successful_scans(self):
        rows = [{"public_uaid": "9007199254740993", "seller_name": "PRIVATE"},
                {"uaid": "9007199254740994", "display_uaid": False},
                {"uaid": None, "userAssetId": "PRIVATE", "uaid\nPRIVATE": "bad"},
                None]
        for data in (rows, dict(enumerate(rows))):
            response = Mock(status_code=200, ok=True)
            response.json.return_value = {"items": {"items": data}}
            listings, _ = api.fetch_market(fetcher=Mock(return_value=response))
            self.assertEqual(len(listings), 3)
            summary = api.uaid_field_summary(listings)
            self.assertIn("public_uaid(digits=1)", summary)
            self.assertIn("display_uaid(false=1)", summary)
            self.assertIn("uaid(digits=1, null=1)", summary)
            self.assertIn("userAssetId(str=1)", summary)
            self.assertIn("recognized public=1/3", summary)
            for forbidden in ("PRIVATE", "seller_name", "9007199254"):
                self.assertNotIn(forbidden, summary)
        self.assertIn("fields: none", api.uaid_field_summary([{"limited_id": 101}]))
