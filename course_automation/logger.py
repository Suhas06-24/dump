"""
logger.py
=========

Structured logging for the bot.

Why a dedicated logger module?
------------------------------
Once the bot is running over hundreds of videos and several hours, the
console output will be your only window into what's happening. We want:

    * timestamps on every line,
    * a per-run rotating log file in ``logs/``,
    * coloured console output for readability,
    * "context" fields (module, lecture, status) attached to each entry.

Beginner notes
--------------
``logging`` is Python's stdlib logging framework. Its mental model:

    * ``Logger``   - what you call (e.g. ``log.info("hi")``)
    * ``Handler``  - where the message goes (console, file, ...)
    * ``Formatter``- how the message is rendered as text
    * ``LogRecord``- the structured object passed between them

We attach extra fields (``module``, ``lecture``) via ``logging.LoggerAdapter``
which is the canonical way to add per-call context without subclassing
``Logger``.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, MutableMapping, Optional

from config import CONFIG, LOGS_DIR


# ---------------------------------------------------------------------------
# ANSI colour codes - the cheap way to colourise terminal output without
# adding a dependency on ``colorama`` or ``rich``.
# ---------------------------------------------------------------------------
_COLOURS = {
    "DEBUG": "\033[36m",       # cyan
    "INFO": "\033[32m",        # green
    "WARNING": "\033[33m",     # yellow
    "ERROR": "\033[31m",       # red
    "CRITICAL": "\033[1;41m",  # red background
}
_RESET = "\033[0m"


class _ColourFormatter(logging.Formatter):
    """A ``Formatter`` that wraps the level name in ANSI colour codes
    when stdout is a TTY.  Falls back to plain text in pipes / files."""

    def __init__(self, use_colour: bool) -> None:
        super().__init__()
        self.use_colour = use_colour

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
        level = record.levelname
        if self.use_colour:
            level = f"{_COLOURS.get(level, '')}{level:<8}{_RESET}"
        else:
            level = f"{level:<8}"

        # ``record.module_name`` and ``record.lecture_name`` are injected
        # by our ``LoggerAdapter`` (see below). We default to empty
        # strings when they are missing so the format string never
        # explodes.
        ctx_module = getattr(record, "module_name", "") or ""
        ctx_lecture = getattr(record, "lecture_name", "") or ""
        ctx = ""
        if ctx_module or ctx_lecture:
            ctx = f"[{ctx_module}{' › ' if ctx_module and ctx_lecture else ''}{ctx_lecture}] "

        msg = record.getMessage()
        line = f"{ts} {level} {ctx}{msg}"

        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


class ContextLogger(logging.LoggerAdapter):
    """A logger that carries module / lecture context.

    Usage::

        log = get_logger()
        log.info("Bot started")            # no context
        scoped = log.bind(module_name="Algebra", lecture_name="Polynomials")
        scoped.info("Playing video")       # logs:  [Algebra › Polynomials] Playing video
    """

    def process(  # type: ignore[override]
        self, msg: str, kwargs: MutableMapping[str, Any]
    ) -> tuple[str, MutableMapping[str, Any]]:
        # ``logging``'s ``extra=`` injects keys onto the LogRecord.  We
        # merge our stored ``self.extra`` with any per-call extras.
        extra = dict(self.extra or {})
        extra.update(kwargs.pop("extra", {}) or {})
        kwargs["extra"] = extra
        return msg, kwargs

    def bind(self, **fields: Any) -> "ContextLogger":
        """Return a new adapter with additional context fields merged in."""
        merged = dict(self.extra or {})
        merged.update(fields)
        return ContextLogger(self.logger, merged)


_INITIALISED = False


def _init_root_logger() -> None:
    global _INITIALISED
    if _INITIALISED:
        return

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_file: Path = LOGS_DIR / f"bot_{datetime.now():%Y%m%d_%H%M%S}.log"

    root = logging.getLogger("course_automation")
    root.setLevel(getattr(logging, CONFIG.log_level.upper(), logging.INFO))
    root.propagate = False
    # Wipe any handlers from previous imports (matters when running tests).
    for h in list(root.handlers):
        root.removeHandler(h)

    # Console handler -----------------------------------------------------
    console = logging.StreamHandler(stream=sys.stdout)
    console.setFormatter(_ColourFormatter(use_colour=sys.stdout.isatty()))
    root.addHandler(console)

    # Rotating file handler ----------------------------------------------
    # Keeps log files manageable - max 5 MB each, 5 backups.
    file_handler = RotatingFileHandler(
        log_file, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(_ColourFormatter(use_colour=False))
    root.addHandler(file_handler)

    _INITIALISED = True
    root.info("Logging initialised - file=%s level=%s", log_file, CONFIG.log_level)


def get_logger(name: Optional[str] = None) -> ContextLogger:
    """Return a configured logger.

    Most callers should just do::

        from logger import get_logger
        log = get_logger(__name__)
    """
    _init_root_logger()
    base = logging.getLogger("course_automation").getChild(name or "app")
    return ContextLogger(base, {})
