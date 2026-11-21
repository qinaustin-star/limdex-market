"""Offline first-send lifecycle checks; no Discord connection or real app data."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import logging
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from core import discord_client as dc
from core import discord_diagnostics as history
from services.discord_sender import DiscordSenderService


class FixtureChannel:
    def __init__(self, reply=True, rate_limit=False):
        self.reply = reply
        self.rate_limit = rate_limit
        self.entered = threading.Event()
        self.cancelled = threading.Event()
        self.calls = 0

    async def send(self, *, content, files):
        self.calls += 1
        if self.rate_limit:
            logging.getLogger("discord.http").warning(
                "We are being rate limited. %s %s responded with 429. Retrying in %.2f seconds.",
                "POST", "https://discord.com/private-fixture-route", 60.0)
        self.entered.set()
        if self.reply:
            return SimpleNamespace(id=101, channel=SimpleNamespace(id=1))
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


class FixtureClient:
    def __init__(self, channel):
        self.channel = channel
        self.user = SimpleNamespace(
            id=1, display_name="private-fixture-user",
            created_at=datetime(2020, 1, 1, tzinfo=timezone.utc))
        self.closed = None

    def event(self, callback):
        self.ready = callback
        return callback

    async def start(self, token):
        self.closed = asyncio.Event()
        await self.ready()
        await self.closed.wait()

    async def close(self):
        self.closed.set()

    def get_channel(self, channel_id):
        return self.channel


class SendDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.folder = Path(directory)
        self.enterContext(mock.patch("core.config.data_dir", return_value=directory))
        self.enterContext(mock.patch.object(dc, "_global_retry_deadline", 0.0))
        connect = socket.socket.connect
        def local_only(sock, address):
            if address[0] not in ("127.0.0.1", "::1", "localhost"):
                raise AssertionError("external network forbidden")
            return connect(sock, address)
        self.enterContext(mock.patch.object(socket.socket, "connect", local_only))

    @contextmanager
    def connected(self, channel):
        client = FixtureClient(channel)
        manager = dc.DiscordManager()
        with mock.patch.object(dc.discord, "Client", return_value=client):
            manager.connect("private-fixture-token", timeout=2)
            try:
                yield manager, client
            finally:
                manager.disconnect()

    def test_acknowledged_send_history_survives_new_service_without_private_data(self):
        with self.connected(FixtureChannel()) as (manager, _):
            result = manager.send("1", "private-fixture-message")
            self.assertEqual(result["id"], "101")
        journal = self.folder / "discord_sender.log"
        self.assertTrue(journal.is_file(), "send history must survive closing the app")
        text = journal.read_text(encoding="utf-8")
        self.assertIn("acknowledged", text)
        for private in ("private-fixture-token", "private-fixture-message",
                        "private-fixture-user"):
            self.assertNotIn(private, text)
        self.assertIn("acknowledged", "\n".join(DiscordSenderService().log_tail()))

    def test_first_scheduled_send_reports_live_stage_then_stops_without_retry(self):
        channel = FixtureChannel(reply=False)
        cfg = {"token": "private-fixture-token", "channel_id": "1",
               "message": "private-fixture-message", "min_interval": 1,
               "max_interval": 1, "attachments": []}
        with self.connected(channel) as (manager, _):
            service = DiscordSenderService()
            service._cfg = lambda: cfg
            send = manager.send
            with mock.patch.object(dc, "manager", manager), \
                    mock.patch("core.config.ensure_ready", return_value={}), \
                    mock.patch.object(manager, "send",
                                      side_effect=lambda *a: send(*a, timeout=0.25)):
                service.start()
                try:
                    self.assertTrue(channel.entered.wait(2))
                    status = service.status()
                    self.assertIn("Discord send request", status.get("activity", ""))
                    self.assertTrue(status["request_in_flight"])
                finally:
                    service._thread.join(3)
                self.assertFalse(service.is_running())
                self.assertNotIn("activity", service.status())
                self.assertEqual(service.status()["errors"], 1)
                self.assertEqual(channel.calls, 1)
                self.assertTrue(manager.status()["recovery_required"])
                self.assertTrue(channel.cancelled.wait(2))
                self.assertIn("unknown", service.status()["last_error"])
        self.assertIn("timed out", (self.folder / "discord_sender.log").read_text())

    def test_confirmed_rate_limit_is_visible_while_request_is_waiting(self):
        channel = FixtureChannel(reply=False, rate_limit=True)
        errors = []
        with self.connected(channel) as (manager, _):
            def send():
                try:
                    manager.send("1", "private-fixture-message", timeout=0.25)
                except dc.DiscordError as error:
                    errors.append(error)
            worker = threading.Thread(target=send)
            worker.start()
            try:
                self.assertTrue(channel.entered.wait(2))
                progress = manager.status().get("send", {})
                self.assertGreater(progress.get("retry_after", 0), 0)
            finally:
                worker.join(3)
            self.assertEqual(len(errors), 1)
        text = (self.folder / "discord_sender.log").read_text()
        self.assertIn("rate limit", text)
        self.assertNotIn("private-fixture-route", text)

    def test_late_ready_event_cannot_revive_timed_out_connection(self):
        manager = dc.DiscordManager()
        manager._state.update(
            recovery_required=True, connected=False, error="fixture timeout")
        manager._ok(FixtureClient(FixtureChannel()))
        self.assertFalse(manager.status()["connected"])
        self.assertEqual(manager.status()["error"], "fixture timeout")

    def test_cancelled_lookup_cannot_dispatch_a_message_after_deadline(self):
        channel = FixtureChannel()
        lookup_done = threading.Event()
        with self.connected(channel) as (manager, client):
            client.get_channel = lambda _: None
            async def fetch(_):
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    lookup_done.set()
                    return channel
            client.fetch_channel = fetch
            with self.assertRaises(dc.DiscordError) as caught:
                manager.send("1", "private-fixture-message", timeout=0.05)
            self.assertTrue(lookup_done.wait(2))
            manager._thread.join(2)
            self.assertEqual(channel.calls, 0, "a cancelled lookup must never send later")
            self.assertEqual(caught.exception.outcome, "rejected")

    def test_closed_loop_is_a_reported_rejection_not_a_raw_exception(self):
        manager = dc.DiscordManager()
        manager._loop = asyncio.new_event_loop()
        manager._loop.close()
        manager._state["connected"] = True
        try:
            manager.send("1", "private-fixture-message")
        except dc.DiscordError as error:
            self.assertEqual(error.outcome, "rejected")
        except Exception as error:
            self.fail(f"raw {type(error).__name__} escaped the send boundary")
        else:
            self.fail("a closed loop cannot acknowledge a send")

    def test_http_rejection_keeps_codes_but_never_response_contents(self):
        channel = FixtureChannel()
        async def rejected(**kwargs):
            raise dc.discord.Forbidden(
                SimpleNamespace(status=403, reason="Forbidden"),
                {"code": 50013, "message": "private-fixture-response"})
        channel.send = rejected
        with self.connected(channel) as (manager, _):
            with self.assertRaises(dc.DiscordError) as caught:
                manager.send("1", "private-fixture-message")
            self.assertEqual(caught.exception.outcome, "rejected")
            self.assertIn("status=403", str(caught.exception))
            self.assertIn("code=50013", str(caught.exception))
            self.assertTrue(manager.status()["connected"])
        text = (self.folder / "discord_sender.log").read_text()
        self.assertIn('"code": 50013', text)
        self.assertNotIn("private-fixture-response", text)

    def test_transport_timeout_is_not_misreported_as_the_outer_request_deadline(self):
        channel = FixtureChannel()
        async def transport_timeout(**kwargs):
            raise TimeoutError("private-fixture-transport-details")
        channel.send = transport_timeout
        with self.connected(channel) as (manager, _):
            with self.assertRaises(dc.DiscordError) as caught:
                manager.send("1", "private-fixture-message", timeout=45)
            self.assertIn("TimeoutError", str(caught.exception))
            self.assertNotIn("timed out after 45", str(caught.exception))
            self.assertEqual(caught.exception.outcome, "unknown")
            self.assertFalse(manager.status()["recovery_required"])
        text = (self.folder / "discord_sender.log").read_text()
        self.assertNotIn("private-fixture-transport-details", text)

    def test_rotating_history_has_bounded_retention_and_ignores_extra_fields(self):
        with mock.patch.object(history, "MAX_BYTES", 256):
            for number in range(50):
                history.record("send failed", status=number, outcome="rejected",
                               token="private-fixture-token",
                               content="private-fixture-message")
        files = list(self.folder.glob("discord_sender.log*"))
        self.assertLessEqual(len(files), 3)
        self.assertTrue(all(p.stat().st_size < 512 for p in files))
        text = "\n".join(history.tail(200))
        self.assertIn('"status": 49', text)
        self.assertNotIn('"status": 0,', text)
        self.assertNotIn("private-fixture", text)

    def test_diagnostic_disk_failure_does_not_turn_an_ack_into_a_send_error(self):
        with self.connected(FixtureChannel()) as (manager, _), \
                mock.patch.object(history, "RotatingFileHandler",
                                  side_effect=PermissionError("private-fixture-path")):
            result = manager.send("1", "private-fixture-message")
            self.assertEqual(result["id"], "101")
            self.assertEqual(manager.status()["send"]["outcome"], "acknowledged")
            self.assertIn("could not be saved", "\n".join(history.tail()))
            self.assertNotIn("private-fixture-path", "\n".join(history.tail()))

    def test_newest_diagnostics_survive_a_full_runtime_log(self):
        service = DiscordSenderService()
        service._log.extend(f"2000-01-01 00:00:00 old entry {i}" for i in range(200))
        history.record("send timed out", outcome="unknown", timeout=45)
        lines = service.log_tail()
        self.assertEqual(len(lines), 200)
        self.assertIn("send timed out", lines[-1])

    def test_disconnect_cleanup_failure_is_reported_as_json(self):
        from webui.server import create_app
        manager = dc.DiscordManager()
        manager._thread = SimpleNamespace(
            is_alive=lambda: True, join=lambda timeout: None)
        manager._state["recovery_required"] = True
        with mock.patch.object(dc, "manager", manager):
            response = create_app().test_client().post("/api/discord/disconnect")
        self.assertEqual(response.status_code, 409)
        self.assertIn("cleanup", response.get_json()["error"])
        self.assertTrue(manager.status()["recovery_required"])

    def test_disconnect_refuses_to_retire_a_running_schedule(self):
        from webui.server import create_app
        from services.registry import registry
        service = DiscordSenderService()
        service._thread = SimpleNamespace(is_alive=lambda: True)
        manager = dc.DiscordManager()
        manager._state["recovery_required"] = True
        with mock.patch.object(dc, "manager", manager), \
                mock.patch.dict(registry, {"dsender": service}):
            client = create_app().test_client()
            state = client.get("/api/discord/state").get_json()
            self.assertTrue(state.get("sender_running"), "recovery must reveal an active schedule")
            response = client.post("/api/discord/disconnect")
        self.assertEqual(response.status_code, 409)
        self.assertTrue(manager.status()["recovery_required"])


if __name__ == "__main__":
    unittest.main()
