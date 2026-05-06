"""
config.py
=========

Central configuration for the course automation bot.

Why a dedicated config module?
------------------------------
Hard-coding URLs, timeouts and selectors directly inside automation logic
makes the code painful to maintain. The portal's HTML may change, the
playback speed you want may change, etc. By centralising every tunable
value in a single dataclass, you can:

    * tweak behaviour without touching the automation logic
    * override values from environment variables (great for CI / Docker)
    * print the full configuration in logs for reproducibility

Beginner notes
--------------
``dataclasses.dataclass`` is a Python decorator that auto-generates
``__init__``, ``__repr__`` and ``__eq__`` for a class whose only job is
to hold data. Think of it as a typed dictionary with attribute access.

``pathlib.Path`` is the modern replacement for ``os.path`` string
manipulation. ``Path("a") / "b"`` joins paths in an OS-agnostic way.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Tuple


# ---------------------------------------------------------------------------
# Filesystem layout
# ---------------------------------------------------------------------------
# ``__file__`` is the absolute path of THIS python file.  ``.resolve().parent``
# gives the directory containing it, which becomes our project root.
PROJECT_ROOT: Path = Path(__file__).resolve().parent

LOGS_DIR: Path = PROJECT_ROOT / "logs"
SCREENSHOTS_DIR: Path = PROJECT_ROOT / "screenshots"
STATE_FILE: Path = PROJECT_ROOT / "state.json"

# Playwright stores cookies, localStorage, sessionStorage and IndexedDB
# inside a "storage state" file. Reusing this file means we don't have to
# log in every run.
STORAGE_STATE_FILE: Path = PROJECT_ROOT / "auth_state.json"


def _env_bool(name: str, default: bool) -> bool:
    """Read a boolean from an environment variable.

    Env vars are always strings, so we map common truthy strings to True.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass
class Config:
    """Runtime configuration for the bot.

    Every attribute has a sane default. Override anything you like by
    setting the matching environment variable (``COURSE_*``) or by
    constructing ``Config(...)`` manually in tests.
    """

    # --- Target portal -----------------------------------------------------
    # The login page where the user is asked to authenticate.
    login_url: str = os.environ.get(
        "COURSE_LOGIN_URL",
        "https://www.cie.org.uk/login",  # placeholder; override per-deployment
    )
    # The dashboard / "my courses" page after login.  The navigator will
    # start its work from here.
    dashboard_url: str = os.environ.get(
        "COURSE_DASHBOARD_URL",
        "https://www.cie.org.uk/my-courses",
    )

    # --- Browser behaviour ------------------------------------------------
    headless: bool = _env_bool("COURSE_HEADLESS", False)
    # Slow-motion adds a delay (ms) between every Playwright action - very
    # useful for visually debugging what the bot is doing.
    slow_mo_ms: int = _env_int("COURSE_SLOW_MO_MS", 0)
    user_agent: str = os.environ.get(
        "COURSE_USER_AGENT",
        # Mainstream Chrome UA, kept reasonably current. We are NOT
        # spoofing fingerprints - we just avoid Playwright's default
        # "HeadlessChrome" UA which some sites flag.
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    )
    viewport_width: int = _env_int("COURSE_VIEWPORT_W", 1366)
    viewport_height: int = _env_int("COURSE_VIEWPORT_H", 768)
    locale: str = os.environ.get("COURSE_LOCALE", "en-US")
    timezone_id: str = os.environ.get("COURSE_TZ", "Asia/Kolkata")

    # --- Playback ---------------------------------------------------------
    # 1.0 = normal, 1.5 = 1.5x, 2.0 = 2x.
    playback_rate: float = _env_float("COURSE_PLAYBACK_RATE", 1.0)
    mute_video: bool = _env_bool("COURSE_MUTE", True)

    # --- Timeouts (milliseconds, matches Playwright's API) ----------------
    default_timeout_ms: int = _env_int("COURSE_TIMEOUT_MS", 30_000)
    navigation_timeout_ms: int = _env_int("COURSE_NAV_TIMEOUT_MS", 60_000)
    # Hard ceiling for a single video. Used so we never get stuck forever
    # on a video whose ``ended`` event never fires.
    video_max_seconds: int = _env_int("COURSE_VIDEO_MAX_SECONDS", 60 * 60 * 3)

    # --- Retries ----------------------------------------------------------
    retry_count: int = _env_int("COURSE_RETRY_COUNT", 3)
    retry_backoff_seconds: float = _env_float("COURSE_RETRY_BACKOFF", 2.0)

    # --- Human-like behaviour --------------------------------------------
    # Range (min, max) in seconds for "small" pauses (e.g. between clicks).
    short_delay_range: Tuple[float, float] = field(default_factory=lambda: (0.4, 1.2))
    # Range for "medium" pauses (e.g. between lectures).
    medium_delay_range: Tuple[float, float] = field(default_factory=lambda: (1.5, 3.5))
    # Range for "long" pauses (e.g. between modules - simulates a coffee
    # break). Helps the activity look more natural.
    long_delay_range: Tuple[float, float] = field(default_factory=lambda: (4.0, 9.0))
    # How often (seconds) the watchdog wiggles the mouse during playback.
    keepalive_interval_seconds: float = _env_float("COURSE_KEEPALIVE_S", 25.0)

    # --- Logging / debugging ---------------------------------------------
    log_level: str = os.environ.get("COURSE_LOG_LEVEL", "INFO")
    take_screenshots_on_error: bool = _env_bool("COURSE_SCREENSHOTS", True)
    verbose_dom_dump: bool = _env_bool("COURSE_DOM_DUMP", False)

    # ---------------------------------------------------------------------
    # Selector hints
    # ---------------------------------------------------------------------
    # We keep selector candidates here, NOT in the navigator, so that adapting
    # to a portal redesign is a one-file change.  Each list is tried in order
    # until one matches - this is the "selector resilience" pattern.
    module_card_selectors: Tuple[str, ...] = field(
        default_factory=lambda: (
            '[data-testid="module-card"]',
            'article[class*="module" i]',
            'div[class*="module-card" i]',
            'a[href*="/module"]',
        )
    )
    lecture_card_selectors: Tuple[str, ...] = field(
        default_factory=lambda: (
            '[data-testid="lecture-card"]',
            'a[href*="/lecture"]',
            'a[href*="/lesson"]',
            'li[class*="lecture" i]',
            'li[class*="lesson" i]',
        )
    )
    # Selector that, when present on a lecture card, indicates it has been
    # completed already.  Multiple are tried.
    completed_marker_selectors: Tuple[str, ...] = field(
        default_factory=lambda: (
            '[data-completed="true"]',
            '[aria-label*="completed" i]',
            'svg[class*="completed" i]',
            'span:has-text("Completed")',
            'i[class*="check" i]',
        )
    )
    mark_complete_button_selectors: Tuple[str, ...] = field(
        default_factory=lambda: (
            'button:has-text("Mark as complete")',
            'button:has-text("Mark complete")',
            'button:has-text("Complete")',
            '[data-action="mark-complete"]',
        )
    )
    next_lecture_button_selectors: Tuple[str, ...] = field(
        default_factory=lambda: (
            'button:has-text("Next")',
            'a:has-text("Next lecture")',
            'a:has-text("Next")',
            '[data-action="next"]',
        )
    )

    # ---------------------------------------------------------------------
    # Helpers
    # ---------------------------------------------------------------------
    def ensure_dirs(self) -> None:
        """Create ``logs/`` and ``screenshots/`` if they don't exist."""
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)


# A single, importable instance.  Most modules will simply do:
#
#     from config import CONFIG
#
# and read attributes off it.  Tests can monkey-patch attributes or build
# their own ``Config(...)`` instance.
CONFIG = Config()
CONFIG.ensure_dirs()
