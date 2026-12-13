"""Bot rejections use actual server timing without hidden resend loops."""
from types import SimpleNamespace
import unittest
from unittest import mock
from core import discord_bot as bot
from core import rate_limits as rate


def reply(status, body=None, headers=None):
    return SimpleNamespace(status_code=status, ok=200 <= status < 300,
                           headers=headers or {}, json=lambda: body)


class BotRateTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict(rate._deadlines, {}, clear=True).start()
        for name in ("_buckets", "_denied"):
            if hasattr(bot, name):
                mock.patch.dict(getattr(bot, name), {}, clear=True).start()
        self.post = mock.patch.object(bot.requests, "post").start()

    def test_long_shared_limit_not_shorter_bucket_or_thirty_seconds(self):
        self.post.return_value = reply(429, {"retry_after": 1336.57}, {
            "Retry-After": "1337", "X-RateLimit-Remaining": "9",
            "X-RateLimit-Reset-After": "64.57", "X-RateLimit-Scope": "shared"})
        self.assertEqual(bot.post("synthetic", "1", {})[2], 1337)
        bot.post("synthetic", "1", {})
        self.assertEqual(self.post.call_count, 1)

    def test_global_and_resource_scope_are_not_confused(self):
        self.post.return_value = reply(429, {"retry_after": 120, "global": True})
        bot.post("synthetic", "1", {})
        bot.post("synthetic", "2", {})
        self.assertEqual(self.post.call_count, 1)
        bot.post("other-synthetic", "2", {})
        self.assertEqual(self.post.call_count, 2)

    def test_success_then_exhaustion_and_unknown_write(self):
        self.post.return_value = reply(200, {"id": "123"}, {
            "X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "20"})
        self.assertTrue(bot.post("synthetic", "1", {})[0])
        self.assertEqual(bot.post("synthetic", "1", {})[1], 429)
        self.assertEqual(self.post.call_count, 1)
        self.post.return_value = reply(503)
        with self.assertRaises(RuntimeError):
            bot.post("other-synthetic", "2", {})

    def test_unknown_429_is_not_an_automatic_retry_and_auth_stops_this_run(self):
        self.post.return_value = reply(429)
        self.assertIsNone(bot.post("synthetic", "1", {})[2])
        self.post.reset_mock()
        self.post.return_value = reply(403, {"code": 50013})
        bot.post("other-synthetic", "2", {})
        bot.post("other-synthetic", "2", {})
        self.assertEqual(self.post.call_count, 1)
