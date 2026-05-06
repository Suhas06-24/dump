"""
main.py
=======

Entry point. Wires together::

    Playwright  ->  SessionManager  ->  CourseNavigator  ->  videos

Run with::

    python main.py

Useful flags:

    python main.py --headless           # Run without a visible window
    python main.py --rate 1.5           # Set playback rate
    python main.py --retry-failed       # Re-attempt previously-failed lectures
    python main.py --reset              # Wipe state and start over

The orchestrator also handles graceful shutdown on Ctrl+C: it asks the
running task to cancel, awaits it briefly, then closes the browser so
the auth state file isn't left half-written.
"""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys
from typing import Optional

from playwright.async_api import async_playwright

from config import CONFIG, STATE_FILE, STORAGE_STATE_FILE
from logger import get_logger
from login import SessionManager
from navigator import CourseNavigator
from progress_tracker import (
    ProgressTracker,
    STATUS_FAILED,
    STATUS_PENDING,
)

log = get_logger(__name__)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Automate watching course videos on a CIE/TCS-style portal"
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run Chromium without a visible window (overrides config)",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Force headed mode (overrides config)",
    )
    parser.add_argument(
        "--rate",
        type=float,
        default=None,
        help="Override the playback rate (e.g. 1.0, 1.5, 2.0)",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete the saved progress file and start over",
    )
    parser.add_argument(
        "--reset-auth",
        action="store_true",
        help="Delete the saved login session and re-authenticate",
    )
    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help="Reset 'failed' lectures back to 'pending' before running",
    )
    parser.add_argument(
        "--login-url",
        default=None,
        help="Override the portal login URL",
    )
    parser.add_argument(
        "--dashboard-url",
        default=None,
        help="Override the post-login dashboard URL",
    )
    return parser.parse_args(argv)


def apply_overrides(args: argparse.Namespace) -> None:
    if args.headless and args.headed:
        log.error("--headless and --headed are mutually exclusive")
        sys.exit(2)
    if args.headless:
        CONFIG.headless = True
    if args.headed:
        CONFIG.headless = False
    if args.rate is not None:
        if args.rate <= 0 or args.rate > 4:
            log.error("Invalid playback rate %.2f", args.rate)
            sys.exit(2)
        CONFIG.playback_rate = args.rate
    if args.login_url:
        CONFIG.login_url = args.login_url
    if args.dashboard_url:
        CONFIG.dashboard_url = args.dashboard_url
    if args.reset and STATE_FILE.exists():
        log.warning("Removing %s (--reset)", STATE_FILE)
        STATE_FILE.unlink()
    if args.reset_auth and STORAGE_STATE_FILE.exists():
        log.warning("Removing %s (--reset-auth)", STORAGE_STATE_FILE)
        STORAGE_STATE_FILE.unlink()


def maybe_retry_failed(tracker: ProgressTracker) -> None:
    """Flip every ``failed`` lecture back to ``pending`` so it gets retried."""
    failed = list(tracker.failed_lectures())
    if not failed:
        log.info("--retry-failed: no failed lectures on record")
        return
    for module_id, lecture_id, lec in failed:
        log.info("Resetting failed lecture: %s", lec.title)
        # ``mark_status`` increments attempts only on FAILED/IN_PROGRESS,
        # so going back to PENDING is safe.
        tracker.mark_status(module_id, lecture_id, STATUS_PENDING)


# ---------------------------------------------------------------------------
# Async entry point
# ---------------------------------------------------------------------------
async def run() -> int:
    tracker = ProgressTracker()

    async with async_playwright() as pw:
        session = SessionManager(pw)
        try:
            page = await session.ensure_logged_in()
            navigator = CourseNavigator(page, tracker)
            await navigator.process_all()
        except KeyboardInterrupt:
            log.warning("Interrupted by user - shutting down")
            return 130
        except Exception as exc:  # noqa: BLE001
            log.error("Fatal error: %s", exc, exc_info=True)
            return 1
        finally:
            log.info("Final progress: %s", tracker.summary())
            await session.close()
    return 0


# ---------------------------------------------------------------------------
# Signal-aware wrapper
# ---------------------------------------------------------------------------
def _install_signal_handlers(loop: asyncio.AbstractEventLoop) -> None:
    """Translate SIGINT/SIGTERM into ``KeyboardInterrupt`` on the running task."""

    def _handler(signame: str) -> None:
        log.warning("Received %s - cancelling tasks", signame)
        for task in asyncio.all_tasks(loop):
            task.cancel()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handler, sig.name)
        except (NotImplementedError, RuntimeError):
            # Windows / nested loops - fall back to default handler.
            pass


def main() -> None:
    args = parse_args()
    apply_overrides(args)

    if args.retry_failed:
        # We need a tracker instance to flip statuses. It's fine to
        # create a temporary one - the JSON file is the source of truth.
        maybe_retry_failed(ProgressTracker())

    log.info(
        "course_automation starting (headless=%s, rate=%.2fx)",
        CONFIG.headless,
        CONFIG.playback_rate,
    )

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    _install_signal_handlers(loop)
    try:
        rc = loop.run_until_complete(run())
    except asyncio.CancelledError:
        rc = 130
    finally:
        loop.close()
    sys.exit(rc)


if __name__ == "__main__":
    main()
