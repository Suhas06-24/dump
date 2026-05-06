"""
cli
===

Command-line interface.  Parses arguments, builds an ``Application``
and runs it under an asyncio event loop with proper signal handling.
"""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys
from typing import Optional

from app import Application
from config.settings import (
    STATE_BACKUPS_DIR,
    STATE_FILE,
    STORAGE_STATE_FILE,
    Settings,
    get_settings,
)
from core.exceptions import ConfigurationError
from infrastructure.logging_setup import configure_logging, get_logger
from infrastructure.persistence import JsonLectureRepository

log = get_logger("cli")


# ---------------------------------------------------------------------------
# Argparse
# ---------------------------------------------------------------------------
def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="course-automation",
        description="Automate watching course videos on a CIE/TCS-style portal",
    )
    p.add_argument("--headless", action="store_true", help="Run Chromium without a window")
    p.add_argument("--headed", action="store_true", help="Force headed mode")
    p.add_argument("--rate", type=float, default=None, help="Playback rate (e.g. 1.5)")
    p.add_argument("--reset", action="store_true", help="Wipe progress and start over")
    p.add_argument(
        "--reset-auth", action="store_true", help="Discard saved login session"
    )
    p.add_argument(
        "--retry-failed",
        action="store_true",
        help="Reset 'failed' lectures back to 'pending' before running",
    )
    p.add_argument("--login-url", default=None, help="Override the portal login URL")
    p.add_argument(
        "--dashboard-url", default=None, help="Override the post-login dashboard URL"
    )
    p.add_argument("--log-level", default=None, help="DEBUG / INFO / WARNING / ERROR")
    return p.parse_args(argv)


# ---------------------------------------------------------------------------
# Override resolution
# ---------------------------------------------------------------------------
def build_settings(args: argparse.Namespace) -> Settings:
    if args.headless and args.headed:
        raise ConfigurationError("--headless and --headed are mutually exclusive")

    settings = get_settings()
    overrides: dict = {}

    if args.headless:
        overrides["browser"] = settings.browser.__class__(
            **{**settings.browser.__dict__, "headless": True}
        )
    if args.headed:
        overrides["browser"] = settings.browser.__class__(
            **{**settings.browser.__dict__, "headless": False}
        )
    if args.rate is not None:
        overrides["playback"] = settings.playback.__class__(
            **{**settings.playback.__dict__, "rate": args.rate}
        )
    if args.login_url:
        overrides["login_url"] = args.login_url
    if args.dashboard_url:
        overrides["dashboard_url"] = args.dashboard_url
    if args.log_level:
        overrides["logging"] = settings.logging.__class__(
            **{**settings.logging.__dict__, "level": args.log_level}
        )

    return settings.with_overrides(**overrides) if overrides else settings


# ---------------------------------------------------------------------------
# Pre-run housekeeping
# ---------------------------------------------------------------------------
def apply_reset_flags(args: argparse.Namespace) -> None:
    if args.reset:
        log.warning("--reset: removing %s and backups", STATE_FILE)
        STATE_FILE.unlink(missing_ok=True)
        for backup in STATE_BACKUPS_DIR.glob("state_*.json"):
            backup.unlink(missing_ok=True)
    if args.reset_auth:
        log.warning("--reset-auth: removing %s", STORAGE_STATE_FILE)
        STORAGE_STATE_FILE.unlink(missing_ok=True)


def maybe_reset_failed(args: argparse.Namespace) -> None:
    if not args.retry_failed:
        return
    repo = JsonLectureRepository()
    n = repo.reset_failed_to_pending()
    log.info("--retry-failed: reset %d failed lectures back to PENDING", n)


# ---------------------------------------------------------------------------
# Signal-aware async entrypoint
# ---------------------------------------------------------------------------
def _install_signal_handlers(loop: asyncio.AbstractEventLoop) -> None:
    def handler(name: str) -> None:
        log.warning("Received %s - cancelling tasks", name)
        for task in asyncio.all_tasks(loop):
            task.cancel()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, handler, sig.name)
        except (NotImplementedError, RuntimeError):
            pass


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)

    apply_reset_flags(args)
    try:
        settings = build_settings(args)
    except ConfigurationError as exc:
        sys.stderr.write(f"Configuration error: {exc}\n")
        return 2

    configure_logging(settings.logging)
    maybe_reset_failed(args)

    log.info(
        "course_automation starting (headless=%s, rate=%.2fx, retry.max_attempts=%d, circuit.enabled=%s)",
        settings.browser.headless,
        settings.playback.rate,
        settings.retry.max_attempts,
        settings.circuit.enabled,
    )

    app = Application.create(settings=settings)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    _install_signal_handlers(loop)
    try:
        rc = loop.run_until_complete(app.run())
    except asyncio.CancelledError:
        rc = 130
    except KeyboardInterrupt:
        rc = 130
    finally:
        loop.close()
    return rc


if __name__ == "__main__":
    sys.exit(main())
