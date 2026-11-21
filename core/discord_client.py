"""Single shared Discord client (discord.py-self) for the Discord Sender tab.

One background thread owns an asyncio event loop running a ``discord.Client``
as the user's own account. The Flask routes and the sender service call the
sync methods here; each marshals its coroutine onto that loop with
``run_coroutine_threadsafe``. Only one account connection exists at a time.
"""
import asyncio
import contextvars
import json
import logging
import os
import re
import threading
import time
import uuid

import discord
from core import discord_diagnostics

# discord.py logs gateway/HTTP chatter (request detail included) to stderr,
# which main.py tees straight into app.log. Keep that file free of it.
logging.getLogger("discord").disabled = True

_global_retry_lock = threading.Lock()
_global_retry_deadline = 0.0
_send_context = contextvars.ContextVar("discord_send_diagnostic", default=None)


class _GlobalRateLimitHandler(logging.Handler):
    """Carry server retry delays across retirement without retaining requests."""
    def emit(self, record):
        global _global_retry_deadline
        if record.name != "discord.http" or not isinstance(record.args, tuple):
            return
        if record.msg == "Global rate limit has been hit. Retrying in %.2f seconds.":
            delay_arg = record.args[0]
        elif record.msg in (
                "We are being rate limited. %s %s responded with 429. Retrying in %.2f seconds.",
                "We are being rate limited. %s %s responded with 429. Timeout of %.2f was too long, erroring instead."):
            delay_arg = record.args[2]
        else:
            return
        try:
            delay = max(0.0, float(delay_arg))
        except (TypeError, ValueError):
            return
        with _global_retry_lock:
            _global_retry_deadline = max(
                _global_retry_deadline, time.monotonic() + delay)
        context = _send_context.get()
        if context is not None:
            manager, diagnostic = context
            with manager._lock:
                diagnostic["retry_until"] = time.monotonic() + delay
            discord_diagnostics.record(
                "Discord rate limit", attempt=diagnostic["attempt"],
                stage=diagnostic["stage"], status=429, retry_after=delay)


_http_logger = logging.getLogger("discord.http")
_http_logger.setLevel(logging.WARNING)
_http_logger.propagate = False
_http_logger.addHandler(_GlobalRateLimitHandler())


def _global_retry_after():
    with _global_retry_lock:
        return max(0.0, _global_retry_deadline - time.monotonic())


class DiscordError(Exception):
    """Connection / API problem with a UI-safe message."""
    def __init__(self, message, outcome="rejected"):
        super().__init__(message)
        self.outcome = outcome


# ---- attachment storage (shared by the routes and the service) ----

def attachments_dir():
    from core import config as core_config
    path = os.path.join(core_config.data_dir(), "discord_sender", "attachments")
    os.makedirs(path, exist_ok=True)
    return path


def attachment_path(name):
    """Absolute path for a stored attachment (basename only: no traversal)."""
    return os.path.join(attachments_dir(), os.path.basename(str(name)))


ATTACHMENT_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif",
    ".mp4", ".webm", ".mov", ".mp3", ".ogg", ".wav", ".m4a",
    ".pdf", ".txt", ".zip",
}
ATTACHMENT_MAX_BYTES = 25 * 1024 * 1024
ATTACHMENT_MAX_FILES = 20


def store_attachment(filename, stream):
    """Save an uploaded stream under a unique name; return that name.

    Extension allowlist + size cap keep a stray upload from filling the disk,
    and a partially written oversized file is removed again.
    """
    from werkzeug.utils import secure_filename
    safe = secure_filename(str(filename or "file")) or "file"
    ext = os.path.splitext(safe)[1].lower()
    if ext not in ATTACHMENT_EXTENSIONS:
        raise ValueError(f"unsupported file type: {ext or 'none'}")
    name = f"{uuid.uuid4().hex[:8]}_{safe}"
    target = attachment_path(name)
    source = getattr(stream, "stream", stream)
    written = 0
    try:
        with open(target, "wb") as fh:
            while True:
                chunk = source.read(64 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > ATTACHMENT_MAX_BYTES:
                    raise ValueError("file too large (max 25 MB)")
                fh.write(chunk)
    except Exception:
        try:
            os.remove(target)
        except OSError:
            pass
        raise
    return name


def referenced_attachments(cfg):
    """Every stored attachment still named by the live config or a saved
    setup. Anything else is an orphan (removing a chip only edits the list)."""
    section = (cfg or {}).get("discord_sender", {}) or {}
    keep = set(section.get("attachments") or [])
    for profile in section.get("profiles") or []:
        if isinstance(profile, dict):
            keep.update(profile.get("attachments") or [])
    for entry in list_setups():
        # Setups live in their own files now, so the prune has to read them
        # from disk - without this, deleting one setup would silently delete
        # image files another saved setup still points at.
        data = read_setup(entry["name"]) or {}
        keep.update(data.get("attachments") or [])
    return {os.path.basename(str(n)) for n in keep}


def prune_attachments(cfg):
    """Delete stored attachment files nothing references any more."""
    with _SETUP_LOCK:
        keep = referenced_attachments(cfg)
        removed = 0
        for entry in os.listdir(attachments_dir()):
            if entry not in keep and os.path.isfile(attachment_path(entry)):
                try:
                    os.remove(attachment_path(entry))
                    removed += 1
                except OSError:
                    pass
    return removed


def drop_dead_attachment_refs(cfg):
    """Remove attachment names whose files no longer exist (deleted by hand,
    lost to a moved data dir, ...) from the live config and every saved
    setup. Returns the dropped names so the UI can strip them too."""
    def live(names):
        return [n for n in names
                if os.path.isfile(attachment_path(n))]
    dropped = []
    section = (cfg or {}).get("discord_sender", {}) or {}
    cur = section.get("attachments") or []
    kept = live(cur)
    dropped += [n for n in cur if n not in kept]
    section["attachments"] = kept
    for profile in section.get("profiles") or []:
        if isinstance(profile, dict):
            cur = profile.get("attachments") or []
            kept = live(cur)
            dropped += [n for n in cur if n not in kept]
            profile["attachments"] = kept
    with _SETUP_LOCK:
        for entry in list_setups():
            data = read_setup(entry["name"])
            if not data:
                continue
            cur = data.get("attachments") or []
            kept = live(cur)
            if len(kept) != len(cur):
                data["attachments"] = kept
                write_setup(entry["name"], data)
            dropped += [n for n in cur if n not in kept]
    return dropped


# ---- saved setups (one file per setup under data\discord setups) ----
#
# Setups used to live inside config.json under discord_sender.profiles, so the
# whole list was one blob: every save rewrote the config, a failed delete left
# no trace, and one bad entry cost you all of them. Each setup is its own file
# now, matching the Trade Bot's save files. Anything already in a config is
# migrated out on first read.

SETUPS_SUBDIR = "discord setups"
SETUP_MAX = 25

_SETUP_LOCK = threading.RLock()


def setup_edit():
    return _SETUP_LOCK


def setups_dir():
    from core import config as core_config
    path = os.path.join(core_config.data_dir(), SETUPS_SUBDIR)
    os.makedirs(path, exist_ok=True)
    return path


def safe_setup_name(name):
    """Sanitise a user-typed name into a safe file stem (no path traversal)."""
    return re.sub(r"[^\w\- ]+", "", str(name or "")).strip()[:60]


def _setup_path(name):
    return os.path.join(setups_dir(), safe_setup_name(name) + ".json")


def read_setup(name):
    """Saved setup dict, or None when missing or unreadable."""
    try:
        with open(_setup_path(name), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def list_setups():
    """[{name, created, attachments, channel_name}] for the load picker."""
    out = []
    try:
        names = sorted(os.listdir(setups_dir()))
    except OSError:
        return out
    for fname in names:
        if not fname.endswith(".json"):
            continue
        data = read_setup(fname[:-5])
        if data is None:
            continue
        out.append({
            "name": fname[:-5],
            "created": data.get("created", 0),
            "attachments": len(data.get("attachments") or []),
            "channel_name": data.get("channel_name", ""),
        })
    return out


def write_setup(name, data):
    name = safe_setup_name(name)
    if not name:
        raise ValueError("name is empty after sanitising")
    with _SETUP_LOCK:
        os.makedirs(setups_dir(), exist_ok=True)
        path = _setup_path(name)
        tmp = "%s.%s.tmp" % (path, uuid.uuid4().hex)
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            os.replace(tmp, path)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return name


def rename_setup(src, dst):
    """(ok, message). Refuses to clobber an existing setup."""
    src_name, dst_name = safe_setup_name(src), safe_setup_name(dst)
    if not src_name or not dst_name:
        return False, "name is empty after sanitising"
    with _SETUP_LOCK:
        if src_name != dst_name and os.path.exists(_setup_path(dst_name)):
            return False, 'a setup named "%s" already exists' % dst_name
        try:
            os.replace(_setup_path(src_name), _setup_path(dst_name))
        except OSError as e:
            return False, str(e)
    return True, dst_name


def delete_setup(name):
    """(ok, message)."""
    with _SETUP_LOCK:
        try:
            os.remove(_setup_path(name))
        except OSError as e:
            return False, str(e)
    return True, name


def migrate_setups_from_config(cfg):
    """Move discord_sender.profiles out of the config into their own files.

    Idempotent: only runs while profiles exist AND no setup files do, so two
    apps sharing one data folder cannot clobber each other. Returns how many
    were written. The originals stay in the config - the route clears them only
    once the files are confirmed written."""
    section = (cfg or {}).get("discord_sender", {}) or {}
    profiles = section.get("profiles") or []
    if not profiles:
        return 0
    with _SETUP_LOCK:
        try:
            already = [f for f in os.listdir(setups_dir()) if f.endswith(".json")]
        except OSError:
            already = []
        if already:
            return 0
        written = 0
        for i, p in enumerate(profiles):
            if not isinstance(p, dict):
                continue
            name = safe_setup_name(p.get("name") or ("setup %d" % (i + 1)))
            data = dict(p)
            data["name"] = name
            data.setdefault("created", 0)
            try:
                write_setup(name, data)
                written += 1
            except (OSError, ValueError):
                continue
    return written


def _icon_url(obj):
    icon = getattr(obj, "icon", None)
    if not icon:
        return None
    try:
        return str(icon.with_size(64).url)
    except Exception:
        return str(getattr(icon, "url", "") or "") or None


def _colour_str(colour):
    if colour is None:
        return None
    value = getattr(colour, "value", colour)
    try:
        return "#%06x" % (int(value) & 0xFFFFFF)
    except (TypeError, ValueError):
        return None


class DiscordManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._thread = None
        self._loop = None
        self._client = None
        self._token = None
        self._settled = threading.Event()  # login finished (ok or failed)
        self._state = self._blank()
        self._send_diagnostic = None

    @staticmethod
    def _blank():
        return {"connected": False, "connecting": False, "recovery_required": False,
                "user": None,
                "user_id": None, "avatar": None, "display_name": None,
                "created": None, "premium": "", "accent": None, "error": None}

    # ---- lifecycle ----
    def status(self):
        with self._lock:
            out = dict(self._state)
            if self._send_diagnostic is not None:
                diagnostic = self._send_diagnostic
                end = diagnostic.get("finished", time.monotonic())
                out["send"] = {
                    "attempt": diagnostic["attempt"],
                    "stage": diagnostic["stage"],
                    "state": diagnostic.get("state", "sending"),
                    "elapsed": round(end - diagnostic["began"], 1),
                    "timeout": diagnostic["timeout"],
                    "outcome": diagnostic.get("outcome"),
                    "retry_after": max(0, diagnostic.get("retry_until", 0)
                                       - time.monotonic()),
                }
        retry_after = _global_retry_after()
        if retry_after:
            out["retry_after"] = retry_after
        return out

    def connect(self, token, timeout=45, wait=True):
        token = (token or "").strip()
        if not token:
            raise DiscordError("no Discord token configured")
        retry_after = _global_retry_after()
        if retry_after:
            raise DiscordError(
                f"Discord rate limit active; retry in {retry_after:.1f}s")
        with self._lock:
            if self._state.get("recovery_required"):
                raise DiscordError(
                    "previous send timed out with unknown delivery; disconnect "
                    "explicitly before reconnecting, after respecting any Discord retry delay",
                    outcome="unknown")
            # same-token login already connected or in flight: do NOT restart
            # it - a second connect() used to kill the running login mid-
            # handshake and pay the whole ~9s gateway wait again
            same_flight = (self._token == token and
                           (self._state["connected"] or self._state["connecting"]))
        if not same_flight:
            self.disconnect()
            with self._lock:
                self._token = token
                self._settled.clear()
                self._state = self._blank()
                self._state["connecting"] = True
                self._thread = threading.Thread(target=self._run, args=(token,),
                                                daemon=True, name="discord")
                self._thread.start()
        if not wait:
            # the guard still enforces the timeout so a hung gateway login
            # can't spin forever when the caller doesn't wait for it
            def _guard():
                if not self._settled.wait(timeout):
                    self._fail("timed out connecting to Discord")
                    self.disconnect()
            threading.Thread(target=_guard, daemon=True,
                             name="discord-guard").start()
            with self._lock:
                return dict(self._state)
        if not self._settled.wait(timeout):
            self._fail("timed out connecting to Discord")
            self.disconnect()
        with self._lock:
            error = self._state.get("error")
            out = dict(self._state)
        if error:
            raise DiscordError(error)
        return out

    def disconnect(self):
        with self._lock:
            client, loop, thread = self._client, self._loop, self._thread
            self._token = None
        if client is not None and loop is not None and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(client.close(), loop).result(10)
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(10)
            if thread.is_alive():
                with self._lock:
                    self._state.update(connected=False, connecting=False,
                                       recovery_required=True)
                raise DiscordError("Discord cleanup is still running; retry disconnect later",
                                   outcome="unknown")
        with self._lock:
            self._thread = None
            self._state.update(connected=False, connecting=False,
                               recovery_required=False,
                               user=None, user_id=None, avatar=None,
                               display_name=None, created=None, premium="",
                               accent=None)
            self._settled.set()

    # ---- thread / loop ----
    def _fail(self, message):
        with self._lock:
            self._state.update(connected=False, connecting=False,
                               error=message)
            self._settled.set()

    def _ok(self, client):
        # display_avatar covers users with no custom avatar (default embed).
        u, av = client.user, getattr(client.user, "display_avatar", None)
        pt = getattr(getattr(u, "premium_type", None), "name", "") or ""
        ac = getattr(u, "accent_colour", None)
        try:
            created = u.created_at.strftime("%b %Y")
        except Exception:
            created = ""
        with self._lock:
            # A queued on_ready must not undo retirement after a send deadline.
            if self._state.get("recovery_required"):
                return
            self._state.update(connected=True, connecting=False, error=None,
                               user=str(u), user_id=str(u.id),
                               avatar=str(av.url) if av else None,
                               display_name=u.display_name or str(u),
                               created=created,
                               premium="" if pt == "none" else pt,
                               accent=str(ac) if ac else None)
            self._settled.set()

    def _run(self, token):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._lock:
            self._loop = loop
        try:
            loop.run_until_complete(self._serve(token))
        except Exception as e:
            self._fail(str(e))
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()
            except Exception:
                pass
            with self._lock:
                self._loop = None
                self._client = None
                if self._state.get("connecting"):
                    self._fail("connection closed before login finished")
                self._state.update(connected=False, connecting=False)
            self._settled.set()

    async def _serve(self, token):
        # guild_subscriptions=False: a self-bot otherwise syncs member/presence
        # lists for EVERY guild during login - the bulk of the ~9s connect.
        # The sender only needs guild + channel lists, unaffected by this.
        client = discord.Client(guild_subscriptions=False)
        with self._lock:
            self._client = client

        @client.event
        async def on_ready():
            self._ok(client)

        try:
            await client.start(token)
        except discord.LoginFailure:
            self._fail("invalid token - Discord rejected the login")
        except Exception as e:
            if "Captcha" in type(e).__name__:
                self._fail("Discord requires a captcha for this login")
            else:
                self._fail(f"connection error: {e}")

        finally:
            await client.close()

    # ---- sync dispatch ----
    def _client_now(self):
        with self._lock:
            return self._client

    def _send_stage(self, diagnostic, stage):
        if diagnostic is None:
            return
        with self._lock:
            if "finished" in diagnostic:
                return
            now = time.monotonic()
            if "stage" in diagnostic and "started" in diagnostic:
                diagnostic.setdefault("stages", []).append(
                    (diagnostic["stage"], now - diagnostic["started"]))
            diagnostic.update(stage=stage, started=now)
        discord_diagnostics.record(
            "stage", attempt=diagnostic.get("attempt"),
            stage=stage, elapsed=now - diagnostic.get("began", now))

    def _call(self, coro, timeout=30, diagnostic=None):
        with self._lock:
            loop, connected = self._loop, self._state["connected"]
            error = self._state.get("error")
        if not connected or loop is None:
            if asyncio.iscoroutine(coro):
                coro.close()
            raise DiscordError(error or "not connected to Discord")
        try:
            fut = asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            if asyncio.iscoroutine(coro):
                coro.close()
            with self._lock:
                self._state.update(connected=False, connecting=False,
                                   error="Discord connection closed before dispatch")
            raise DiscordError("Discord connection closed before dispatch") from None
        try:
            return fut.result(timeout)
        except TimeoutError as error:
            # Future.result raises the same class for its own deadline and for
            # an already-finished coroutine's transport timeout. Only the former
            # leaves a request running and requires retiring the shared client.
            if fut.done() and not fut.cancelled() and fut.exception() is error:
                if diagnostic is not None:
                    diagnostic["error_type"] = "TimeoutError"
                raise DiscordError(
                    "Discord request failed (TimeoutError)", outcome="unknown") from None
            # a timed-out call keeps running on the gateway loop - cancel it
            # or later sends queue behind a wedged request
            with self._lock:
                if diagnostic is not None:
                    # Close admission before cancellation: an awaited lookup may
                    # finish despite cancellation, but must not post afterwards.
                    diagnostic["error_type"] = "TimeoutError"
                    diagnostic["timed_out"] = True
            fut.cancel()
            stage = diagnostic.get("stage", "request") if diagnostic else "request"
            elapsed = (time.monotonic() - diagnostic["started"]
                       if diagnostic and "started" in diagnostic else timeout)
            finished = (", ".join(f"{name}={duration:.1f}s"
                                  for name, duration in diagnostic.get("stages", []))
                        if diagnostic else "")
            message = (f"Discord request timed out after {timeout}s "
                       f"(stage={stage}, elapsed={elapsed:.1f}s"
                        f"{'; completed ' + finished if finished else ''})")
            with self._lock:
                self._state.update(connected=False, connecting=False,
                                   recovery_required=True, error=message)
                client = self._client
            discord_diagnostics.record(
                "connection retired", attempt=(diagnostic or {}).get("attempt"),
                stage=stage, outcome=("unknown" if (diagnostic or {}).get(
                    "dispatched", True) else "rejected"), timeout=timeout)
            if client is not None and loop.is_running():
                closing = client.close()
                try:
                    cleanup = asyncio.run_coroutine_threadsafe(closing, loop)
                    cleanup.add_done_callback(
                        lambda done: None if done.cancelled() else done.exception())
                except Exception:
                    closing.close()
            raise DiscordError(message,
                               outcome="unknown")
        except DiscordError:
            raise
        except Exception as e:
            rejected = (isinstance(e, discord.HTTPException)
                        and 400 <= (e.status or 0) < 500)
            status = getattr(e, "status", None)
            retry_after = getattr(e, "retry_after", None)
            detail = type(e).__name__
            if diagnostic is not None:
                diagnostic["error_type"] = detail
            if isinstance(status, int):
                detail += f", status={status}"
                if diagnostic is not None:
                    diagnostic["status"] = status
            code = getattr(e, "code", None)
            if isinstance(code, int):
                detail += f", code={code}"
                if diagnostic is not None:
                    diagnostic["code"] = code
            if isinstance(retry_after, (int, float)) and retry_after >= 0:
                detail += f", retry_after={retry_after:g}s"
            raise DiscordError(f"Discord request failed ({detail})",
                               outcome="rejected" if rejected else "unknown")

    # ---- read API ----
    def guilds(self):
        return self._call(self._guilds())

    async def _guilds(self):
        client = self._client_now()
        out = [{"id": str(g.id), "name": g.name, "icon": _icon_url(g)}
               for g in client.guilds]
        out.sort(key=lambda d: d["name"].lower())
        return out

    def folders(self):
        return self._call(self._folders())

    async def _folders(self):
        client = self._client_now()
        settings = client.settings
        if settings is None:
            settings = await client.fetch_settings()
        out = []
        for folder in settings.guild_folders:
            colour = getattr(folder, "color", None) or getattr(folder, "colour", None)
            out.append({
                "id": str(folder.id) if folder.id is not None else None,
                "name": folder.name,
                "color": _colour_str(colour),
                "guild_ids": [str(getattr(g, "id", g))
                              for g in folder.guilds],
            })
        return out

    async def _viewer(self, guild, client):
        """The self Member, fetched when the gateway cache does not have it."""
        me = guild.me
        if me is None:
            try:
                me = await guild.fetch_member(client.user.id)
            except Exception:
                me = None
        return me

    @staticmethod
    def _can_view(channel, me):
        # The gateway hands us channels the account cannot view; Discord's own
        # client hides them. Without a resolved member, do not over-filter.
        if me is None:
            return True
        try:
            return bool(channel.permissions_for(me).view_channel)
        except Exception:
            return True

    def channels(self, guild_id):
        return self._call(self._channels(guild_id))

    async def _channels(self, guild_id):
        client = self._client_now()
        guild = client.get_guild(int(guild_id))
        if guild is None:
            guild = await client.fetch_guild(int(guild_id))
        me = await self._viewer(guild, client)
        sendable = (discord.ChannelType.text, discord.ChannelType.news)
        groups = []
        for category, chans in guild.by_category():
            rows = [{"id": str(c.id), "name": c.name}
                    for c in chans if getattr(c, "type", None) in sendable
                    and self._can_view(c, me)]
            if not rows:
                continue
            groups.append({"id": str(category.id) if category else None,
                           "name": category.name if category else None,
                           "channels": rows})
        return groups

    # ---- write API ----
    def send(self, channel_id, content, file_paths=None, timeout=None):
        files = file_paths or []
        if timeout is None:
            # uploads need room; a bare text post answers in seconds, so a
            # short cap fails fast instead of sitting on "Sending..." for 2 min
            timeout = 120 if files else 45
        now = time.monotonic()
        diagnostic = {"attempt": uuid.uuid4().hex[:12], "began": now,
                      "stage": "Discord dispatch", "started": now,
                      "timeout": timeout, "files": len(files), "dispatched": False}
        with self._lock:
            self._send_diagnostic = diagnostic
        discord_diagnostics.record(
            "send started", attempt=diagnostic["attempt"],
            timeout=timeout, files=len(files))
        try:
            result = self._call(self._send(channel_id, content, files, diagnostic),
                                timeout=timeout, diagnostic=diagnostic)
        except DiscordError as error:
            # No message request was made if lookup or local file loading failed.
            if not diagnostic["dispatched"]:
                error.outcome = "rejected"
            with self._lock:
                diagnostic.update(state="failed", outcome=error.outcome,
                                  finished=time.monotonic())
            discord_diagnostics.record(
                "send timed out" if diagnostic.get("timed_out") else "send failed",
                attempt=diagnostic["attempt"], stage=diagnostic["stage"],
                elapsed=diagnostic["finished"] - now, outcome=error.outcome,
                error_type=diagnostic.get("error_type"),
                status=diagnostic.get("status"), code=diagnostic.get("code"))
            if error.outcome == "unknown":
                raise DiscordError(
                    f"{error}. Delivery unknown — check the channel before retrying.",
                    outcome="unknown") from None
            raise
        else:
            with self._lock:
                diagnostic.update(state="sent", outcome="acknowledged",
                                  finished=time.monotonic())
            discord_diagnostics.record(
                "send acknowledged", attempt=diagnostic["attempt"],
                elapsed=diagnostic["finished"] - now, outcome="acknowledged")
            return result

    async def _send(self, channel_id, content, file_paths, diagnostic=None):
        token = _send_context.set((self, diagnostic)) if diagnostic is not None else None
        try:
            return await self._send_request(channel_id, content, file_paths, diagnostic)
        finally:
            if token is not None:
                _send_context.reset(token)

    async def _send_request(self, channel_id, content, file_paths, diagnostic):
        client = self._client_now()
        self._send_stage(diagnostic, "channel lookup")
        channel = client.get_channel(int(channel_id))
        if channel is None:
            channel = await client.fetch_channel(int(channel_id))
        self._send_stage(diagnostic, "file preparation")
        files = []
        try:
            for path in file_paths:
                files.append(discord.File(path))
            self._send_stage(diagnostic, "Discord send request")
            if diagnostic is not None:
                with self._lock:
                    if diagnostic.get("timed_out") or "finished" in diagnostic:
                        raise asyncio.CancelledError()
                    diagnostic["dispatched"] = True
            msg = await channel.send(content=(content or None), files=files or None)
        finally:
            for f in files:
                try:
                    f.close()
                except Exception:
                    pass
        return {"id": str(msg.id), "channel_id": str(msg.channel.id)}


manager = DiscordManager()
