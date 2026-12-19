"""Explicit Discord Sender destinations, independent of alert routing."""
from contextlib import ExitStack
from pathlib import Path
import re

from core import discord_bot, discord_connect, discord_vault
from core.discord_client import DiscordError, ATTACHMENT_EXTENSIONS, attachment_path


def resolve(channel_id):
    """Pin the webhook identity for this run. Never retain its credential."""
    value = str(channel_id or "")
    if value.isascii() and value.isdigit():
        return None  # Existing account setup.
    match = re.fullmatch(r"webhook:([1-9][0-9]{0,19})", value)
    if match and not discord_connect.offline():
        channel = match[1]
        try:
            hook = discord_vault.lookup(channel)
        except (OSError, ValueError, discord_vault.VaultError):
            hook = None
        if hook:
            return channel, hook[0]
    raise DiscordError("Choose a connected Discord channel.")


def send(target, cfg):
    channel, hook_id = target
    message = cfg.get("message") or ""
    names = cfg.get("attachments") or []
    if not isinstance(message, str) or len(message) > 2000:
        raise DiscordError("Use up to 2,000 characters.")
    if not isinstance(names, list) or len(names) > 10:
        raise DiscordError("Choose up to 10 attachments.")
    if not message.strip() and not names:
        raise DiscordError("Write a message or add a file.")
    try:
        with ExitStack() as stack:
            uploads = {}
            for i, name in enumerate(names):
                path = Path(attachment_path(name))
                if (path.name != name or path.suffix.lower() not in ATTACHMENT_EXTENSIONS
                        or path.is_symlink() or not path.is_file() or ":" in name):
                    raise DiscordError("Remove or replace the missing attachment.")
                uploads[f"files[{i}]"] = (name, stack.enter_context(path.open("rb")))
            return discord_bot.send_message(channel, hook_id, message, uploads)
    except discord_bot.DeliveryUnknown:
        raise DiscordError("Delivery unknown. Check the channel before retrying.",
                           outcome="unknown") from None
    except discord_bot.Rejected as error:
        if error.status in (401, 403, 404):
            raise DiscordError("Reconnect this Discord channel.") from None
        if error.status == 429:
            raise DiscordError("Discord rate limit reached. Try again later.") from None
        raise DiscordError(f"Discord declined the message (HTTP {error.status}).") from None
    except OSError:
        raise DiscordError("Could not read the attachment.") from None
