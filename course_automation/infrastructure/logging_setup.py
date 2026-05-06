"""
infrastructure.logging_setup
============================

Stdlib ``logging`` + a ``ContextLogger`` adapter that carries
per-lecture context tags through the call stack.

What changed vs. the old flat module
------------------------------------
* configuration is a function call (``configure_logging(settings)``)
  instead of a side-effect at import time;
* configuring is idempotent;
* the logger names follow the ``course_automation.<package>.<module>``
  convention so external tools can filter by subsystem.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, MutableMapping, Optional

from config.settings import LOGS_DIR, LoggingSettings

# ANSI colours - cheap, dependency-free.
_COLOURS = {
    "DEBUG": "\033[36m",
    "INFO": "\033[32m",
    "WARNING": "\033[33m",
    "ERROR": "\033[31m",
    "CRITICAL": "\033[1;41m",
}
_RESET = "\033[0m"

ROOT_LOGGER_NAME = "course_automation"

_configured = False


# ---------------------------------------------------------------------------
# Formatter
# ---------------------------------------------------------------------------
class _ColourFormatter(logging.Formatter):
    def __init__(self, *, use_colour: bool) -> None:
        super().__init__()
        self.use_colour = use_colour

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created).strftime("%H:%M:%S")
        level = record.levelname
        if self.use_colour:
            level = f"{_COLOURS.get(level, '')}{level:<8}{_RESET}"
        else:
            level = f"{level:<8}"

        ctx_module = getattr(record, "module_name", "") or ""
        ctx_lecture = getattr(record, "lecture_name", "") or ""
        ctx_op = getattr(record, "operation", "") or ""
        prefix = ""
        bits = [b for b in (ctx_module, ctx_lecture, ctx_op) if b]
        if bits:
            prefix = "[" + " › ".join(bits) + "] "

        # Show the logger's tail (e.g. "workflows.lecture") so we can
        # attribute log lines to a layer at a glance.
        scope = record.name.split(".", 1)[-1]

        line = f"{ts} {level} {scope:<26} {prefix}{record.getMessage()}"
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


# ---------------------------------------------------------------------------
# Adapter that carries context fields
# ---------------------------------------------------------------------------
class ContextLogger(logging.LoggerAdapter):
    """Logger that carries arbitrary key/value context fields.

    Use ``log.bind(module_name=..., lecture_name=...)`` to derive a new
    adapter that prepends those fields to every record.
    """

    def process(  # type: ignore[override]
        self, msg: str, kwargs: MutableMapping[str, Any]
    ) -> tuple[str, MutableMapping[str, Any]]:
        extra = dict(self.extra or {})
        extra.update(kwargs.pop("extra", {}) or {})
        kwargs["extra"] = extra
        return msg, kwargs

    def bind(self, **fields: Any) -> "ContextLogger":
        merged = dict(self.extra or {})
        merged.update(fields)
        return ContextLogger(self.logger, merged)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
def configure_logging(settings: Optional[LoggingSettings] = None) -> Path:
    """Idempotently configure the root logger.

    Returns the path of the rotating log file.
    """
    global _configured
    settings = settings or LoggingSettings()
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOGS_DIR / f"bot_{datetime.now():%Y%m%d_%H%M%S}.log"

    root = logging.getLogger(ROOT_LOGGER_NAME)
    root.setLevel(getattr(logging, settings.level.upper(), logging.INFO))
    root.propagate = False

    if _configured:
        return log_file
    _configured = True

    for h in list(root.handlers):
        root.removeHandler(h)

    console = logging.StreamHandler(stream=sys.stdout)
    console.setFormatter(_ColourFormatter(use_colour=sys.stdout.isatty()))
    root.addHandler(console)

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=settings.file_max_bytes,
        backupCount=settings.file_backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(_ColourFormatter(use_colour=False))
    root.addHandler(file_handler)

    root.info("Logging initialised - file=%s level=%s", log_file, settings.level)
    return log_file


def get_logger(name: Optional[str] = None) -> ContextLogger:
    """Return a ``ContextLogger`` under ``course_automation.<name>``."""
    base = logging.getLogger(ROOT_LOGGER_NAME).getChild(name or "app")
    return ContextLogger(base, {})
