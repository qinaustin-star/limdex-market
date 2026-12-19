"""Discord Sender service: post one message (optionally with attachments) to a
single connected channel on a repeating interval.

Settings live-apply: the message, attachments and interval are re-read every
cycle, so edits take effect without a restart. The account connection is shared
with the webui (core.discord_client.manager) and stays up after Stop.
"""
import json
import math
import random
import time
from datetime import datetime
from pathlib import Path

from core import state
from services.base import BaseService


class DiscordSenderService(BaseService):
    NAME = "dsender"

    def status(self):
        from core import discord_client
        out = super().status()
        progress = discord_client.manager.status().get("send")
        if out["running"] and progress and progress["state"] == "sending":
            stage = progress["stage"]
            wait = progress.get("retry_after", 0)
            if wait > 0:
                stage = f"Discord rate-limit wait ({wait:.0f}s remaining)"
            out["activity"] = (f"{stage} — {progress['elapsed']:.0f}s / "
                               f"{progress['timeout']:g}s deadline")
            if out["phase"] == "stopping":
                out["activity"] = "Stopping — " + out["activity"]
        return out

    def log_tail(self, n=200):
        from core import discord_diagnostics
        lines = discord_diagnostics.tail(n) + super().log_tail(n)
        return sorted(lines, key=lambda line: line[:23])[-n:]

    def log(self, message):
        from core.debug import scrub
        self._log.append(datetime.now().isoformat(
            sep=" ", timespec="milliseconds") + " " + scrub(message))

    def _cfg(self):
        from core import config as core_config
        return core_config.ensure_ready().get("discord_sender", {})

    def _interval(self, cfg):
        """(lo, hi) minutes, ordered and floored at 0; (0, 0) when unset."""
        def num(v):
            try:
                n = float(v)
                return n if n > 0 and math.isfinite(n * 60) else 0.0
            except (TypeError, ValueError, OverflowError):
                return 0.0
        lo, hi = num(cfg.get("min_interval")), num(cfg.get("max_interval"))
        if hi <= 0:
            hi = lo
        if lo <= 0:
            lo = hi
        if lo > hi:
            lo, hi = hi, lo
        return lo, hi

    @staticmethod
    def _auto_stop(cfg):
        try:
            n = int(cfg.get("auto_stop") or 0)
        except (TypeError, ValueError):
            return 0
        return n if n > 0 else 0

    def _files(self, cfg):
        import os
        from core import discord_client
        names = cfg.get("attachments") or []
        paths = [discord_client.attachment_path(n) for n in names]
        return [p for p in paths if os.path.exists(p)]

    @staticmethod
    def _read_schedule(channel_id):
        try:
            path = Path(state.store_path("discord_sender_state.json"))
            schedule = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(schedule, dict) and schedule.get("channel_id") == str(channel_id):
                deadline = float(schedule["next_send_at"])
                sent = schedule["sent"]
                if math.isfinite(deadline) and deadline > 0 and type(sent) is int and sent >= 0:
                    return deadline, sent
        except (KeyError, OSError, TypeError, ValueError, OverflowError):
            pass
        return None

    def _save_schedule(self, channel_id, deadline, sent):
        try:
            path = Path(state.store_path("discord_sender_state.json"))
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "channel_id": str(channel_id), "next_send_at": deadline, "sent": sent,
            }), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            self.log("Could not save the Discord Sender resume timer.")

    def _wait(self, deadline):
        """Sleep in 1s slices so Stop lands instantly and the countdown
        shown in the UI stays live."""
        while not self._stop_event.is_set():
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            mm, ss = divmod(math.ceil(remaining), 60)
            self._stats["activity"] = f"Next send in {mm}:{ss:02d}"
            self.sleep(min(1.0, remaining))

    def run(self, *, resume=False, expected_channel=None):
        from core import sender_channel
        from core import config as core_config
        from core import discord_client

        cfg = self._cfg()
        self._debug_cfg = core_config.ensure_ready()
        token = (cfg.get("token") or "").strip()
        channel_id = cfg.get("channel_id")
        if not channel_id:
            self.log("no channel selected - stopping")
            self._stats["last_error"] = "no channel selected"
            return
        lo, hi = self._interval(cfg)
        if hi <= 0:
            self.log("no send interval set - stopping")
            self._stats["last_error"] = "no send interval set"
            return

        try:
            if expected_channel is not None and expected_channel != channel_id:
                raise discord_client.DiscordError("Channel changed. Start sending again.")
            target = sender_channel.resolve(channel_id)
            if not target:
                if not token:
                    raise discord_client.DiscordError("no Discord token configured")
                status = discord_client.manager.status()
                if status.get("recovery_required"):
                    raise discord_client.DiscordError(
                        "previous send timed out with unknown delivery; "
                        "explicitly disconnect before reconnecting")
                if not status.get("connected"):
                    discord_client.manager.connect(token)
                self.log(f"connected as {discord_client.manager.status().get('user')}")
        except discord_client.DiscordError as e:
            self.log(f"Discord login failed: {e}")
            self._stats["last_error"] = str(e)
            return

        auto_stop = self._auto_stop(cfg)
        schedule = self._read_schedule(channel_id) if resume else None
        deadline, sent = schedule or (0, 0)
        self._stats.update({"sent": sent, "errors": 0})
        self._stats.pop("last_error", None)
        self.log(f"sending every {lo:g}-{hi:g} min"
                 + (f", auto-stop after {auto_stop}" if auto_stop else ""))
        if auto_stop and sent >= auto_stop:
            self.log(f"reached auto-stop limit ({auto_stop}) - stopping")
            return
        if resume:
            if schedule is None:
                deadline = time.time() + random.uniform(lo, hi) * 60
                self._save_schedule(channel_id, deadline, sent)
            self._wait(deadline)

        while not self._stop_event.is_set():
            # live-apply edits between sends
            shared = core_config.ensure_ready()
            self._debug_cfg = shared
            cfg = self._cfg()
            message = cfg.get("message") or ""
            files = cfg.get("attachments") if target else self._files(cfg)
            lo, hi = self._interval(cfg)
            # Legacy account setups allow live channel changes. Never cross
            # transports or redirect a scheduled webhook to a different channel.
            next_channel = cfg.get("channel_id")
            if not target and str(next_channel).isascii() and str(next_channel).isdigit():
                channel_id = next_channel
            if next_channel != channel_id or hi <= 0:
                self._stats["last_error"] = "Channel or interval changed. Start sending again."
                self.log(self._stats["last_error"])
                return

            self._stats["activity"] = "Sending message…"
            try:
                with self._send_boundary() as admitted:
                    if not admitted:
                        return
                    # If the app exits during an in-flight send, allow a full
                    # interval before another attempt on resume.
                    self._save_schedule(channel_id, time.time() + hi * 60, self._stats["sent"])
                    if target:
                        sender_channel.send(target, cfg)
                    else:
                        discord_client.manager.send(channel_id, message, files)
                    self._stats["sent"] += 1
                    deadline = time.time() + random.uniform(lo, hi) * 60
                    self._save_schedule(channel_id, deadline, self._stats["sent"])
                try:
                    shared = core_config.ensure_ready()
                    tok = shared.get("app", {}).get("bot_token") or ""
                    ch = cfg.get("confirm_channel_id") or ""
                    if tok and ch:
                        from core import discord_bot
                        discord_bot.post(tok, ch, {"embeds": [{
                            "title": "Discord Sender: message sent",
                            "color": 3447003,
                            "description": "channel {0} - {1} attachment(s)".format(
                                channel_id, len(files) if files else 0)}]})
                except Exception:
                    pass
                self.log(f"sent #{self._stats['sent']}"
                         + (f" with {len(files)} attachment(s)" if files else ""))
            except discord_client.DiscordError as e:
                self._stats["errors"] += 1
                self._stats["last_error"] = str(e)
                self.log(f"send failed: {e} - stopping")
                from core.debug import scrub
                print(f"[Discord Sender] send failed: {scrub(e)}")
                return

            if auto_stop and self._stats["sent"] >= auto_stop:
                self.log(f"reached auto-stop limit ({auto_stop}) - stopping")
                return

            self._wait(deadline)
        self._stats.pop("activity", None)
