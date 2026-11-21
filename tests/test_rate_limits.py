"""Provider clock units and cancellable, scoped deadlines."""
import unittest
from unittest import mock
from core import rate_limits as rate


class RateLimitTests(unittest.TestCase):
    def test_reset_units_and_long_shared_resource_delay(self):
        cases = [
            ("roblox_open_cloud", {"x-ratelimit-reset": "20"}, None, 20),
            ("discord", {"x-ratelimit-reset": "1800000020"}, None, 20),
            ("rolimons_web", {"x-ratelimit-reset": "1800000020"}, None, 20),
            ("retry_after_only", {"x-ratelimit-reset": "1800000020"}, None, 5),
            ("discord", {"Retry-After": "1337", "X-RateLimit-Remaining": "9",
                         "X-RateLimit-Reset-After": "64.57"},
             {"retry_after": 1336.57, "global": False}, 1337),
            ("discord", {}, {"retry_after": 9000}, 9000),
        ]
        for profile, headers, body, expected in cases:
            with self.subTest(profile=profile, expected=expected):
                self.assertEqual(rate.rate_delay(profile, 429, headers, body,
                    wall_now=1800000000, fallback_delay=5)[0], expected)

    def test_dates_invalid_hints_and_healthy_quota(self):
        from email.utils import formatdate
        self.assertEqual(rate.rate_delay("retry_after_only", 429, {
            "Retry-After": formatdate(1800000120, usegmt=True)},
            wall_now=1800000000)[0], 120)
        for raw in ("nan", "inf", "-1", "bad"):
            self.assertEqual(rate.rate_delay("retry_after_only", 429,
                {"Retry-After": raw}, fallback_delay=5)[0], 5)
        self.assertIsNone(rate.rate_delay("discord", 200, {
            "X-RateLimit-Remaining": "9", "X-RateLimit-Reset-After": "60"})[0])
        self.assertIsNone(rate.rate_delay("rolimons_web", 429, {
            "cf-mitigated": "challenge", "Retry-After": "60"})[0])

    def test_shared_deadline_only_grows_and_stop_cancels(self):
        now = [100.0]
        scope = ("test", id(self))
        with mock.patch.object(rate.time, "monotonic", side_effect=lambda: now[0]):
            rate.defer(scope, 120)
            rate.defer(scope, 2)
            self.assertEqual(rate.remaining(scope), 120)
            self.assertEqual(rate.remaining(("unrelated", id(self))), 0)
            self.assertFalse(rate.wait_ready(scope, stop_check=lambda: True))
            def advance(delay):
                now[0] += delay
            self.assertTrue(rate.wait_ready(scope, sleep=advance))
            self.assertEqual(now[0], 220)
