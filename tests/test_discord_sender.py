"""Tests for the Discord Sender service, client manager and routes (no network)."""
import asyncio
import io
import os
import shutil
import tempfile
import unittest
from unittest import mock

import discord

from core import config as core_config
from core import discord_client as dc
from core import state
from services.discord_sender import DiscordSenderService
from webui import server as srv


class _FakeManager:
    def __init__(self, connected=False):
        self.sent = []
        self.connected = connected
        self.user = "tester#0001"
        self.fail_with = None

    def status(self):
        return {"connected": self.connected, "connecting": False,
                "user": self.user if self.connected else None,
                "user_id": "1" if self.connected else None, "error": None}

    def connect(self, token, wait=True):
        if not token:
            raise dc.DiscordError("no Discord token configured")
        self.connected = True
        return self.status()

    def send(self, channel_id, content, files=None):
        if self.fail_with:
            raise dc.DiscordError(self.fail_with)
        self.sent.append((channel_id, content, files))
        return {"id": str(len(self.sent))}


class _CfgFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_dsender_")
        p = mock.patch.object(state, "data_dir", lambda: self._tmp)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        seed = mock.patch.object(core_config, "seed_from_originals", lambda: None)
        seed.start()
        self.addCleanup(seed.stop)
        core_config.ensure_ready(force=True)

    def _set(self, **values):
        cfg = core_config.ensure_ready(force=True)
        cfg["discord_sender"].update(values)
        core_config.save_config(cfg)


class TestIntervalMath(unittest.TestCase):
    def setUp(self):
        self.svc = DiscordSenderService()

    def test_unset_is_zero(self):
        self.assertEqual(self.svc._interval({}), (0.0, 0.0))

    def test_fixed_point(self):
        self.assertEqual(self.svc._interval({"min_interval": 25,
                                             "max_interval": 25}), (25.0, 25.0))

    def test_range_orders_and_blanks_fill(self):
        self.assertEqual(self.svc._interval({"min_interval": 30,
                                             "max_interval": 20}), (20.0, 30.0))
        self.assertEqual(self.svc._interval({"min_interval": 15} ), (15.0, 15.0))
        self.assertEqual(self.svc._interval({"max_interval": 15} ), (15.0, 15.0))

    def test_bad_values_are_zero(self):
        self.assertEqual(self.svc._interval({"min_interval": "x",
                                             "max_interval": None}), (0.0, 0.0))

    def test_auto_stop_parsing(self):
        self.assertEqual(self.svc._auto_stop({}), 0)
        self.assertEqual(self.svc._auto_stop({"auto_stop": "7"}), 7)
        self.assertEqual(self.svc._auto_stop({"auto_stop": -3}), 0)
        self.assertEqual(self.svc._auto_stop({"auto_stop": "no"}), 0)


class TestServiceRun(_CfgFixture):
    def test_no_token_stops_without_connecting(self):
        self._set(channel_id="9", message="hi", min_interval=1, max_interval=1)
        fake = _FakeManager()
        with mock.patch.object(dc, "manager", fake):
            DiscordSenderService().run()
        self.assertEqual(fake.sent, [])

    def test_no_channel_stops(self):
        self._set(token="t", message="hi", min_interval=1, max_interval=1)
        fake = _FakeManager()
        with mock.patch.object(dc, "manager", fake):
            DiscordSenderService().run()
        self.assertEqual(fake.sent, [])

    def test_no_interval_stops(self):
        self._set(token="t", channel_id="9", message="hi",
                  min_interval=0, max_interval=0)
        fake = _FakeManager()
        with mock.patch.object(dc, "manager", fake):
            DiscordSenderService().run()
        self.assertEqual(fake.sent, [])

    def test_sends_until_auto_stop(self):
        self._set(token="t", channel_id="9", message="hello",
                  min_interval=0.001, max_interval=0.001, auto_stop=2)
        svc = DiscordSenderService()
        fake = _FakeManager()
        with mock.patch.object(dc, "manager", fake):
            svc.run()
        self.assertEqual(len(fake.sent), 2)
        self.assertEqual(fake.sent[0], ("9", "hello", []))
        self.assertEqual(svc.status()["sent"], 2)

    def test_resume_waits_only_the_remaining_time_and_keeps_auto_stop_count(self):
        self._set(token="t", channel_id="9", message="hello",
                  min_interval=1, max_interval=1, auto_stop=2)
        clock = 1000
        send_times = []
        fake = _FakeManager(connected=True)
        original_send = fake.send

        def send(*args):
            send_times.append(clock)
            return original_send(*args)

        def sleep(seconds):
            nonlocal clock
            clock += seconds

        previous = DiscordSenderService()
        resumed = DiscordSenderService()
        with (mock.patch.object(dc, "manager", fake),
              mock.patch.object(fake, "send", side_effect=send),
              mock.patch("services.discord_sender.time.time", side_effect=lambda: clock),
              mock.patch.object(previous, "sleep", side_effect=lambda _: previous.stop()),
              mock.patch.object(resumed, "sleep", side_effect=sleep)):
            previous.run()
            clock += 35
            resumed.run(resume=True)
            DiscordSenderService().run(resume=True)

        self.assertEqual(send_times, [1000, 1060])
        self.assertEqual(resumed.status()["sent"], 2)

    def test_resume_without_matching_history_waits_a_full_interval(self):
        self._set(token="t", channel_id="9", message="hello", min_interval=1, max_interval=None)
        svc = DiscordSenderService()
        svc._save_schedule("8", 999, 1)
        fake = _FakeManager(connected=True)
        with (mock.patch.object(dc, "manager", fake),
              mock.patch("services.discord_sender.time.time", return_value=1000),
              mock.patch.object(svc, "sleep", side_effect=lambda _: svc.stop())):
            svc.run(resume=True)

        self.assertEqual(fake.sent, [])
        self.assertEqual(svc._read_schedule("9"), (1060, 0))

    def test_resume_sends_when_saved_deadline_has_passed(self):
        self._set(token="t", channel_id="9", message="hello",
                  min_interval=1, max_interval=1, auto_stop=2)
        svc = DiscordSenderService()
        svc._save_schedule("9", 999, 1)
        fake = _FakeManager(connected=True)
        with (mock.patch.object(dc, "manager", fake),
              mock.patch("services.discord_sender.time.time", return_value=1000),
              mock.patch.object(svc, "sleep", side_effect=AssertionError("unexpected wait"))):
            svc.run(resume=True)

        self.assertEqual(len(fake.sent), 1)

    def test_send_error_stops_and_records(self):
        self._set(token="t", channel_id="9", message="hi",
                  min_interval=0.001, max_interval=0.001)
        svc = DiscordSenderService()
        fake = _FakeManager()
        fake.fail_with = "channel not found"
        with mock.patch.object(dc, "manager", fake):
            svc.run()
        self.assertEqual(svc.status()["errors"], 1)
        self.assertEqual(svc.status()["last_error"], "channel not found")


class _Upload:
    """Minimal stand-in for a werkzeug FileStorage."""

    def __init__(self, filename, payload=b"payload"):
        self.filename = filename
        self.stream = io.BytesIO(payload)


class TestAttachmentStorage(_CfgFixture):
    def test_store_and_resolve(self):
        up = _Upload(r"..\evil\x.png")
        name = dc.store_attachment(up.filename, up)
        self.assertTrue(name.endswith("x.png"))
        self.assertNotIn("..", name)
        path = dc.attachment_path(name)
        self.assertEqual(os.path.dirname(path), dc.attachments_dir())
        self.assertEqual(os.path.basename(path), name)

    def test_attachment_path_strips_dirs(self):
        self.assertEqual(os.path.basename(dc.attachment_path("../../secret")),
                         "secret")

    def test_rejects_other_extensions(self):
        with self.assertRaises(ValueError):
            dc.store_attachment("evil.exe", _Upload("evil.exe"))

    def test_oversize_is_rejected_and_cleaned(self):
        big = b"x" * (dc.ATTACHMENT_MAX_BYTES + 1)
        with self.assertRaises(ValueError):
            dc.store_attachment("big.png", _Upload("big.png", big))
        self.assertEqual(os.listdir(dc.attachments_dir()), [])

    def test_prune_drops_orphans_only(self):
        living = dc.store_attachment("a.png", _Upload("a.png"))
        dc.store_attachment("b.png", _Upload("b.png"))
        cfg = {"discord_sender": {"attachments": [living], "profiles": []}}
        self.assertEqual(dc.prune_attachments(cfg), 1)
        self.assertEqual(os.listdir(dc.attachments_dir()), [living])

    def test_prune_keeps_profile_attachments(self):
        name = dc.store_attachment("a.png", _Upload("a.png"))
        cfg = {"discord_sender": {"attachments": [],
                                  "profiles": [{"attachments": [name]}]}}
        self.assertEqual(dc.prune_attachments(cfg), 0)


class TestManager(_CfgFixture):
    def test_blank_status(self):
        st = dc.DiscordManager().status()
        self.assertFalse(st["connected"])
        self.assertIsNone(st["error"])

    def test_call_without_connection_raises(self):
        async def coro():
            return 1
        with self.assertRaises(dc.DiscordError):
            dc.DiscordManager()._call(coro())

    def test_connect_requires_token(self):
        with self.assertRaises(dc.DiscordError):
            dc.DiscordManager().connect("  ")


class _Perms:
    def __init__(self, view):
        self.view_channel = view


class _Chan:
    def __init__(self, cid, name, ctype=discord.ChannelType.text, view=True):
        self.id = cid
        self.name = name
        self.type = ctype
        self._view = view

    def permissions_for(self, member):
        return _Perms(self._view)


class _Category:
    def __init__(self, cid, name):
        self.id = cid
        self.name = name
        self.position = 0


class _Guild:
    def __init__(self, me, groups):
        self._me = me
        self._groups = groups

    @property
    def me(self):
        return self._me

    def by_category(self):
        return self._groups


class _Client:
    def __init__(self, guild=None):
        self._guild = guild
        self.user = type("U", (), {"id": 42})()

    def get_guild(self, guild_id):
        return self._guild


class TestChannelFilter(unittest.TestCase):
    def setUp(self):
        self.mgr = dc.DiscordManager()

    def test_can_view_is_permissive_without_member(self):
        self.assertTrue(self.mgr._can_view(_Chan(1, "x", view=False), None))

    def test_can_view_follows_the_permission(self):
        self.assertFalse(self.mgr._can_view(_Chan(1, "x", view=False), object()))
        self.assertTrue(self.mgr._can_view(_Chan(2, "y", view=True), object()))

    def test_channels_hides_unviewable_and_unsendable(self):
        cat = _Category(10, "Info")
        guild = _Guild(object(), [(cat, [_Chan(1, "general"),
                                          _Chan(2, "secret", view=False),
                                          _Chan(3, "vc",
                                                ctype=discord.ChannelType.voice)])])
        self.mgr._client = _Client(guild)
        groups = asyncio.run(self.mgr._channels("10"))
        self.assertEqual(groups[0]["name"], "Info")
        self.assertEqual([c["name"] for c in groups[0]["channels"]], ["general"])

    def test_channels_without_member_are_not_over_filtered(self):
        guild = _Guild(None, [(None, [_Chan(1, "a", view=False)])])
        self.mgr._client = _Client(guild)
        groups = asyncio.run(self.mgr._channels("10"))
        self.assertEqual([c["name"] for c in groups[0]["channels"]], ["a"])
        self.assertIsNone(groups[0]["id"])


class TestDiscordRoutes(_CfgFixture):
    def setUp(self):
        super().setUp()
        self.app = srv.create_app().test_client()
        self.fake = _FakeManager()

    def test_start_route_passes_resume_option_only_for_discord_resume(self):
        from services.registry import registry

        with mock.patch.object(registry["dsender"], "start", return_value=True) as start:
            self.assertEqual(self.app.post("/api/dsender/start", json={"resume": True}).status_code, 200)
            start.assert_called_once_with(resume=True)
            start.reset_mock()
            self.assertEqual(self.app.post("/api/dsender/start").status_code, 200)
            start.assert_called_once_with()

    def test_masked_config_hides_token(self):
        self._set(token="SUPER-SECRET-TOKEN")
        body = self.app.get("/api/config").get_json()
        self.assertEqual(body["discord_sender"]["token"], srv.MASK)
        full = self.app.get("/api/config?full=1").get_json()
        self.assertEqual(full["discord_sender"]["token"], "SUPER-SECRET-TOKEN")

    def test_state_is_public(self):
        with mock.patch.object(dc, "manager", self.fake):
            body = self.app.get("/api/discord/state").get_json()
        self.assertFalse(body["connected"])

    def test_connect_without_token_is_400(self):
        with mock.patch.object(dc, "manager", self.fake):
            r = self.app.post("/api/discord/connect", json={})
        self.assertEqual(r.status_code, 400)

    def test_connect_with_token_ok(self):
        with mock.patch.object(dc, "manager", self.fake):
            r = self.app.post("/api/discord/connect", json={"token": "abc"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["connected"])

    def test_guilds_and_folders(self):
        self.fake.connected = True
        self.fake.guilds = lambda: [{"id": "1", "name": "G", "icon": None}]
        self.fake.folders = lambda: [{"id": "f", "name": "F", "color": None,
                                      "guild_ids": ["1"]}]
        with mock.patch.object(dc, "manager", self.fake):
            body = self.app.get("/api/discord/guilds").get_json()
        self.assertEqual(body["guilds"][0]["name"], "G")
        self.assertEqual(body["folders"][0]["guild_ids"], ["1"])

    def test_channels_requires_numeric_guild(self):
        with mock.patch.object(dc, "manager", self.fake):
            r = self.app.get("/api/discord/channels?guild_id=abc")
        self.assertEqual(r.status_code, 400)

    def test_send_test_uses_connected_client(self):
        self._set(token="t", channel_id="9", message="yo")
        with mock.patch.object(dc, "manager", self.fake):
            r = self.app.post("/api/discord/send-test")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.fake.sent[0][0], "9")

    def test_send_test_without_channel_is_400(self):
        self._set(token="t", channel_id=None)
        with mock.patch.object(dc, "manager", self.fake):
            r = self.app.post("/api/discord/send-test")
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
