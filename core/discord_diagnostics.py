"""Permanent, bounded Discord send history. Never accepts request contents."""
from collections import deque
from datetime import datetime
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
import threading

MAX_BYTES = 256 * 1024
BACKUP_COUNT = 2
_lock = threading.RLock()
_write_error = None
_FIELDS = {"attempt", "stage", "elapsed", "timeout", "files", "outcome",
           "status", "code", "retry_after", "error_type"}
_STAGES = {"Discord dispatch", "channel lookup", "file preparation", "Discord send request"}
_EVENTS = {"send started", "stage", "send acknowledged", "send failed",
           "send timed out", "Discord rate limit", "connection retired"}


def _path():
    from core import config
    return os.path.join(config.data_dir(), "discord_sender.log")


def record(event, **fields):
    """Allowlisted metadata only; logging failure must not change delivery."""
    global _write_error
    if event not in _EVENTS:
        return
    safe = {}
    for key, value in fields.items():
        if key not in _FIELDS:
            continue
        if isinstance(value, (int, float)) and math.isfinite(value):
            safe[key] = round(value, 2)
        elif key == "stage" and value in _STAGES:
            safe[key] = value
        elif key == "outcome" and value in {"acknowledged", "rejected", "unknown"}:
            safe[key] = value
        elif key == "attempt" and isinstance(value, str) and len(value) == 12 \
                and all(c in "0123456789abcdef" for c in value):
            safe[key] = value
        elif key == "error_type" and isinstance(value, str) \
                and value.isidentifier() and len(value) <= 80:
            safe[key] = value
    line = (datetime.now().isoformat(sep=" ", timespec="milliseconds") + " " + event + " "
            + json.dumps(safe, ensure_ascii=True, sort_keys=True))
    with _lock:
        handler = None
        try:
            handler = RotatingFileHandler(
                _path(), maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT,
                encoding="utf-8")
            # emit normally suppresses disk errors. Keep them visible in the UI,
            # without allowing diagnostic I/O to interrupt a send.
            def failed(_record):
                global _write_error
                _write_error = "Send history could not be saved to disk."
            handler.handleError = failed
            _write_error = None
            handler.emit(logging.LogRecord(
                "discord.sender.history", logging.INFO, "", 0, line, (), None))
        except OSError:
            _write_error = "Send history could not be saved to disk."
        finally:
            if handler is not None:
                try:
                    handler.close()
                except OSError:
                    _write_error = "Send history could not be saved to disk."


def tail(n=200):
    """Read previous runs as well as this one, oldest to newest."""
    lines = deque(maxlen=n)
    with _lock:
        path = _path()
        for name in [path + f".{i}" for i in range(BACKUP_COUNT, 0, -1)] + [path]:
            try:
                with open(name, encoding="utf-8", errors="replace") as stream:
                    lines.extend(line.rstrip("\n") for line in stream)
            except OSError:
                pass
        if _write_error:
            lines.append(_write_error)
    return list(lines)
