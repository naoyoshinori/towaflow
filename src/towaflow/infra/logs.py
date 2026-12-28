"""The Daemon log (docs/design/architecture.md): one file for the whole TowaFlow process.

Events are written with `event(source, message, **fields)` as one line of text followed by `key=value` pairs. The
prompt of an Agent is never written: `command_text` keeps the template of every option that uses `{{ prompt }}`.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import re
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qsl, quote, urlsplit

from .command_contract import CommandContractError, split_options
from .redaction import redact_argv, redact_text
import contextlib

LOG_FILE = "daemon.log"
_LOGGERS = ("towaflow", "uvicorn")
logging.getLogger("towaflow").addHandler(logging.NullHandler())  # no output until configure_logging runs
_MARK = "_towaflow_handler"
_PROMPT = re.compile(r"{{\s*prompt(?:_file)?\s*}}")
_PLAIN = re.compile(r"^[A-Za-z0-9_./:@%+,=\-{}~]+$")
_SENSITIVE_QUERY = re.compile(
    r"token|secret|password|passwd|api[_-]?key|authorization|cookie|session|ticket", re.IGNORECASE
)
_SOURCES = {"uvicorn.access": "api", "uvicorn.error": "system", "uvicorn": "system"}


def _text(value: object) -> str:
    text = str(value)
    if text and _PLAIN.match(text):
        return text
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def event(source: str, message: str, *, level: int = logging.INFO, **fields: object) -> None:
    """Write one entry of the Daemon log; fields that are None are left out."""
    pairs = "".join(f" {key}={_text(value)}" for key, value in fields.items() if value is not None)
    logging.getLogger(f"towaflow.{source}").log(level, message + pairs)


def command_text(options: str, argv: Sequence[str]) -> str:
    """The command as it was started, except that an option using `{{ prompt }}` is shown as its template."""
    shown = [_text(argv[0])] if argv else []
    try:
        templates = split_options(options)
    except CommandContractError:
        templates = ()
    for template, value in zip(templates, argv[1:], strict=False):
        shown.append(template if _PROMPT.search(template) else _text(value))
    return " ".join(redact_argv(shown))


def duration_text(seconds: float) -> str:
    return f"{seconds:.1f}s"


class _Format(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        source = _SOURCES.get(record.name) or record.name.rsplit(".", 1)[-1]
        stamp = datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="seconds")
        line = f"{stamp} {record.levelname:<7} {source:<8} {record.getMessage()}"
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return redact_text(line)  # every Daemon log line passes here: no secret in a message, a field or a traceback


class _MaskQuery(logging.Filter):
    """Keeps a secret that someone put in a URL out of the access line."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) and "?" in args[2]:
            split = urlsplit(args[2])
            query = "&".join(
                f"{quote(name)}=***" if _SENSITIVE_QUERY.search(name) else f"{quote(name)}={quote(value)}"
                for name, value in parse_qsl(split.query, keep_blank_values=True)
            )
            record.args = (args[0], args[1], f"{split.path}?{query}", *args[3:])
        return True


def reset_logging() -> None:
    for name in _LOGGERS:
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            if getattr(handler, _MARK, False):
                logger.removeHandler(handler)
                handler.close()


class _PrivateRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """RotatingFileHandler that keeps 0o600 permissions on every newly created/rotated log file."""

    def _open(self):
        os.close(os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
        with contextlib.suppress(OSError):
            os.chmod(self.baseFilename, 0o600)
        return super()._open()


class _LoggingSettings(Protocol):
    @property
    def level(self) -> str: ...
    @property
    def max_file_mib(self) -> int: ...
    @property
    def backup_count(self) -> int: ...


def configure_logging(home: Path, settings: _LoggingSettings, *, console: bool) -> Path:
    """Send the logs of TowaFlow and of the web server to daemon.log (appending, rotated by size) and, when asked,
    to standard output. Calling it again replaces the handlers it installed before."""
    reset_logging()
    path = Path(home) / LOG_FILE
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):
        os.chmod(path.parent, 0o700)
    max_bytes = 0 if settings.backup_count == 0 else settings.max_file_mib * 1024 * 1024
    handlers: list[logging.Handler] = [
        _PrivateRotatingFileHandler(path, maxBytes=max_bytes, backupCount=settings.backup_count, encoding="utf-8")
    ]
    if console:
        handlers.append(logging.StreamHandler(sys.stdout))
    level = getattr(logging, settings.level)
    for handler in handlers:
        setattr(handler, _MARK, True)
        handler.setFormatter(_Format())
        handler.addFilter(_MaskQuery())
    for name in _LOGGERS:
        logger = logging.getLogger(name)
        logger.setLevel(level)
        logger.propagate = False
        for handler in handlers:
            logger.addHandler(handler)
    return path
