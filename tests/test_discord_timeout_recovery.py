import concurrent.futures
import asyncio
import time
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import discord.http

from core.discord_client import DiscordError, DiscordManager
from services.discord_sender import DiscordSenderService


class DiscordTimeoutRecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch("core.config.data_dir", return_value=folder))

    def test_non_global_retry_delay_survives_retirement(self):
        import logging
        from core import discord_client
        with mock.patch.object(discord_client, "_global_retry_deadline", 0.0):
            logging.getLogger("discord.http").warning(
                "We are being rate limited. %s %s responded with 429. Retrying in %.2f seconds.",
                "POST", "fixture", 600.0)
            manager = DiscordManager()
            manager.disconnect()
            self.assertGreater(manager.status().get("retry_after", 0), 599)
            with self.assertRaisesRegex(DiscordError, "rate limit"):
                manager.connect("fixture")

    def test_serve_awaits_actual_client_http_cleanup_after_gateway_exits(self):
        import discord
        async def exercise():
            manager = DiscordManager()
            client = discord.Client()
            gateway_done = asyncio.Event()
            cleaned = []
            async def start(token):
                await gateway_done.wait()
            async def close_http():
                gateway_done.set()
                await asyncio.sleep(0.01)
                cleaned.append(True)
            client.start = start
            client.http.close = close_http
            with mock.patch("core.discord_client.discord.Client", return_value=client):
                serving = asyncio.create_task(manager._serve("fixture"))
                await asyncio.sleep(0)
                closing = asyncio.create_task(client.close())
                await serving
                self.assertEqual(cleaned, [True])
                await closing
        asyncio.run(exercise())

    def test_disconnect_does_not_allow_reuse_while_old_thread_is_alive(self):
        manager = DiscordManager()
        manager._thread = mock.Mock(is_alive=lambda: True)
        manager._state.update(connected=False, recovery_required=True)
        with self.assertRaises(DiscordError):
            manager.disconnect()
        self.assertTrue(manager.status()["recovery_required"])
        self.assertIsNotNone(manager._thread)

    def test_attachment_preparation_failure_closes_already_open_files(self):
        async def exercise():
            manager = DiscordManager()
            channel = mock.Mock()
            manager._client = mock.Mock(get_channel=lambda _: channel)
            first = mock.Mock()
            with mock.patch("core.discord_client.discord.File",
                            side_effect=[first, OSError("fixture")]):
                with self.assertRaises(OSError):
                    await manager._send("1", "fixture", ["one", "two"])
            first.close.assert_called_once()
        asyncio.run(exercise())

    def test_installed_http_client_global_429_deadline_survives_cancellation(self):
        manager = DiscordManager()
        with mock.patch("core.discord_client._global_retry_deadline", 0.0,
                        create=True):
            async def exercise():
                original_sleep = asyncio.sleep
                http = discord.http.HTTPClient(loop=asyncio.get_running_loop())
                http._started = True
                http._global_over = asyncio.Event()
                http._global_over.set()
                http.headers = SimpleNamespace(
                    client_hints={}, user_agent="fixture",
                    encoded_super_properties="fixture")
                http._HTTPClient__session = mock.Mock()
                response = mock.Mock(
                    status_code=429,
                    headers={"content-type": "application/json",
                             "Retry-After": "3600", "Via": "fixture"},
                    atext=mock.AsyncMock(return_value=
                        '{"global":true,"retry_after":3600,"message":"fixture"}'))
                http._HTTPClient__session.request = mock.AsyncMock(
                    return_value=response)
                sleep_started = asyncio.Event()
                slept = []

                async def controlled_sleep(seconds):
                    if seconds != 3600:
                        return await original_sleep(seconds)
                    slept.append(seconds)
                    sleep_started.set()
                    await asyncio.Future()

                route = discord.http.Route(
                    "POST", "/channels/{channel_id}/messages", channel_id=1)
                with mock.patch("discord.http.asyncio.sleep",
                                side_effect=controlled_sleep):
                    task = asyncio.create_task(http.request(route, json={}))
                    await asyncio.wait_for(sleep_started.wait(), timeout=1)
                    self.assertTrue(sleep_started.is_set())
                    status = manager.status()
                    self.assertEqual(slept, [3600.0])
                    self.assertFalse(http._global_over.is_set())
                    self.assertGreaterEqual(status["retry_after"], 3599)
                    asyncio.get_running_loop().call_soon(task.cancel)
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    self.assertFalse(http._global_over.is_set())

            asyncio.run(exercise())
            manager.disconnect()
            with self.assertRaisesRegex(DiscordError, "rate limit"):
                manager.connect("fixture")

    def test_cancelled_global_rate_limit_retires_client_without_reopening_gate(self):
        manager = DiscordManager()
        loop = mock.Mock(is_running=lambda: True)
        manager._loop = loop
        client = mock.Mock()
        manager._client = client
        manager._state["connected"] = True
        gate = __import__("asyncio").Event()
        gate.clear()

        async def request_waiting_on_discord_global_gate():
            await gate.wait()

        future = mock.Mock()
        future.result.side_effect = concurrent.futures.TimeoutError()
        request = request_waiting_on_discord_global_gate()
        with mock.patch("core.discord_client.asyncio.run_coroutine_threadsafe",
                        return_value=future) as schedule:
            with self.assertRaises(DiscordError) as caught:
                manager._call(request, timeout=0.01)
        request.close()  # The scheduling mock never consumes the coroutine.
        self.assertEqual(caught.exception.outcome, "unknown")
        self.assertFalse(gate.is_set())
        self.assertTrue(manager.status()["recovery_required"])
        future.cancel.assert_called_once()
        self.assertEqual(schedule.call_count, 2)  # timed-out request, then client.close()
        self.assertIs(schedule.call_args.args[1], loop)

    def test_timeout_keeps_unknown_outcome_and_invalidates_readiness(self):
        manager = DiscordManager()
        manager._loop = mock.Mock(is_running=lambda: True)
        client = mock.Mock()
        manager._client = client
        manager._state.update(connected=True, error=None)
        future = mock.Mock()
        future.result.side_effect = concurrent.futures.TimeoutError()
        diagnostic = {"stage": "channel lookup", "started": time.monotonic() - 2.5}
        with mock.patch("core.discord_client.asyncio.run_coroutine_threadsafe",
                        return_value=future):
            with self.assertRaises(DiscordError) as caught:
                manager._call(object(), timeout=0.01, diagnostic=diagnostic)
        self.assertEqual(caught.exception.outcome, "unknown")
        self.assertFalse(manager.status()["connected"])
        self.assertIn("timed out", manager.status()["error"])
        self.assertIn("channel lookup", str(caught.exception))
        self.assertIn("2.5s", str(caught.exception))
        future.cancel.assert_called_once()
        client.close.assert_called_once_with()
        with self.assertRaisesRegex(DiscordError, "disconnect explicitly"):
            manager.connect("fixture")
        manager.disconnect()
        self.assertFalse(manager.status()["recovery_required"])

    def test_channel_reload_applies_to_next_send(self):
        service = DiscordSenderService()
        service._debug_cfg = {}
        configs = [
            {"token": "fixture", "channel_id": "101", "message": "old",
             "min_interval": 1, "max_interval": 1, "attachments": []},
            {"token": "fixture", "channel_id": "102", "message": "new",
             "min_interval": 1, "max_interval": 1, "attachments": []},
        ]
        service._cfg = mock.Mock(side_effect=configs)
        manager = mock.Mock()
        manager.status.return_value = {"connected": True}
        manager.send.side_effect = lambda *args: service._stop_event.set()
        with mock.patch("core.config.ensure_ready", return_value={"app": {}}), \
             mock.patch("core.discord_client.manager", manager), \
             mock.patch.object(service, "_files", return_value=[]):
            service.run()
        manager.send.assert_called_once_with("102", "new", [])


if __name__ == "__main__":
    unittest.main()
