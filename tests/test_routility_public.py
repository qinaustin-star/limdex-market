"""Exercise both public feed paths without sending HTTP requests."""
import json
import unittest
from email.utils import formatdate
from unittest.mock import patch

import requests

from core import rate_limits, routility_ads as ads, routility_aliases as items, updates


class PublicReadsTest(unittest.TestCase):
    def setUp(self):
        items._reset_for_tests()
        self.addCleanup(items._reset_for_tests)
        self.start(patch.object(rate_limits, "_deadlines", {}))
        self.clock = self.start(patch.object(rate_limits.time, "monotonic", return_value=100.0))
        self.netrc = self.start(patch("requests.sessions.get_netrc_auth",
                                      return_value=("synthetic", "synthetic")))
        self.send = self.start(patch.object(requests.Session, "send", side_effect=self.respond))
        self.status = 200
        self.headers = {}
        self.payload = {"items": [{"id": 101, "acr": "XYZ", "value": 800}], "ads": []}

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def respond(self, request, **kwargs):
        response = requests.Response()
        response.status_code = self.status
        response.url = request.url
        response.headers.update(self.headers)
        response._content = json.dumps(self.payload).encode("utf8")
        return response

    def test_public_reads_use_no_netrc_proxy_or_account_credentials(self):
        self.assertEqual(items.get_aliases(), {"101": ["xyz"]})
        self.assertEqual(ads.fetch_ads(0, lambda: False), [])
        self.netrc.assert_not_called()
        self.assertEqual([call.args[0].url for call in self.send.call_args_list],
                         [items.URL, ads.ADS + "?page=0"])
        for call in self.send.call_args_list:
            request = call.args[0]
            self.assertEqual(request.method, "GET")
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertFalse(call.kwargs["proxies"])
            self.assertIn("Limdex-Market/" + updates.VERSION, request.headers["User-Agent"])
            for header in ("Authorization", "Proxy-Authorization", "Cookie"):
                self.assertNotIn(header, request.headers)

    def test_item_cooldown_limits_ads_and_does_not_extend_stale_cache(self):
        self.assertEqual(items.get_prices()["101"]["routility_value"], 800)
        self.clock.return_value = 161
        self.status, self.headers = 429, {"Retry-After": "600"}
        self.assertEqual(items.get_prices()["101"]["routility_value"], 800)
        self.assertEqual(rate_limits.remaining(ads.FEED_SCOPE), 600)
        self.status, self.headers = 200, {}
        self.clock.return_value = 401
        self.assertEqual(items.get_prices(), {})
        self.assertEqual(items.trade_bundle_ids(), {})
        with self.assertRaises(requests.RequestException):
            ads.fetch_ads(0, lambda: False)
        self.assertEqual(self.send.call_count, 2)
        self.clock.return_value = 761
        self.assertEqual(items.get_aliases(), {"101": ["xyz"]})
        self.assertEqual(self.send.call_count, 3)

    def test_ad_http_date_cooldown_applies_to_items(self):
        self.status = 503
        self.headers = {"Date": formatdate(1800000000, usegmt=True),
                        "Retry-After": formatdate(1800000200, usegmt=True)}
        with self.assertRaises(requests.RequestException):
            ads.fetch_ads(0, lambda: False)
        self.assertEqual(rate_limits.remaining(ads.FEED_SCOPE), 200)
        self.clock.return_value = 299
        self.status, self.headers = 200, {}
        self.assertEqual(items.get_items(), {})
        self.assertEqual(self.send.call_count, 1)
        self.clock.return_value = 300
        self.assertEqual(items.get_aliases(), {"101": ["xyz"]})

    def test_exhausted_successful_page_pauses_before_next_page(self):
        self.headers = {"X-RateLimit-Remaining": "0", "Retry-After": "90"}
        self.payload = {"ads": [{"id": str(i)} for i in range(ads.PAGE_SIZE)]}
        with self.assertRaises(requests.RequestException):
            ads.fetch_ads(1, lambda: False)
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(rate_limits.remaining(ads.FEED_SCOPE), 90)

    def test_invalid_limit_hints_have_a_conservative_fallback(self):
        self.status, self.headers = 429, {"Retry-After": "nan"}
        self.assertEqual(items.get_aliases(), {})
        self.assertEqual(rate_limits.remaining(ads.FEED_SCOPE), 60)
        self.assertEqual(self.send.call_count, 1)

    def test_explicit_retry_after_on_success_still_limits_the_next_request(self):
        self.headers = {"Retry-After": "90"}
        self.assertEqual(items.get_aliases(), {"101": ["xyz"]})
        self.assertEqual(rate_limits.remaining(ads.FEED_SCOPE), 90)
        self.clock.return_value = 170
        self.assertEqual(items.get_aliases(), {"101": ["xyz"]})
        self.assertEqual(self.send.call_count, 1)

    def test_slow_failed_response_does_not_serve_data_past_expiry(self):
        self.assertEqual(items.get_aliases(), {"101": ["xyz"]})
        self.clock.return_value = 399

        def timeout(*args, **kwargs):
            self.clock.return_value = 402
            raise requests.Timeout()

        self.send.side_effect = timeout
        self.assertEqual(items.get_aliases(), {})
        self.assertEqual(self.send.call_count, 2)

    def test_challenge_cannot_replace_a_valid_cache_entry(self):
        self.assertEqual(items.get_aliases(), {"101": ["xyz"]})
        self.clock.return_value = 161
        self.headers = {"cf-mitigated": "challenge"}
        self.payload = {"items": [{"id": 2}]}
        self.assertEqual(items.get_aliases(), {"101": ["xyz"]})
        self.assertEqual(rate_limits.remaining(ads.FEED_SCOPE), 60)
        self.assertEqual(self.send.call_count, 2)
