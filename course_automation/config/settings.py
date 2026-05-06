"""
config.settings
===============

Strongly-typed runtime configuration.

Compared with the old flat ``config.py``, this version:

* uses a frozen-ish dataclass + ``Settings.from_env(...)`` factory so
  settings are explicit and immutable after construction (changes go
  through ``settings.with_overrides(...)``);
* groups related settings into nested dataclasses (``BrowserSettings``,
  ``RetrySettings``, ``HumanSettings``) so the call sites read clearly;
* validates inputs in ``__post_init__`` and raises
  ``ConfigurationError`` for anything obviously wrong;
* is testable - any test can build a ``Settings(...)`` with the values
  it cares about and pass it explicitly.

The old module-level ``CONFIG`` global is intentionally gone; callers
receive their settings via constructor injection.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Tuple

from core.exceptions import ConfigurationError


# ---------------------------------------------------------------------------
# Filesystem layout
# ---------------------------------------------------------------------------
PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
LOGS_DIR: Path = PROJECT_ROOT / "logs"
SCREENSHOTS_DIR: Path = PROJECT_ROOT / "screenshots"
STATE_FILE: Path = PROJECT_ROOT / "state.json"
STATE_BACKUPS_DIR: Path = PROJECT_ROOT / "state_backups"
STORAGE_STATE_FILE: Path = PROJECT_ROOT / "auth_state.json"


# ---------------------------------------------------------------------------
# Env helpers
# ---------------------------------------------------------------------------
def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigurationError(
            f"Invalid integer for {name}", context={"value": raw}
        ) from exc


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigurationError(
            f"Invalid float for {name}", context={"value": raw}
        ) from exc


# ---------------------------------------------------------------------------
# Sub-settings
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class BrowserSettings:
    headless: bool = False
    slow_mo_ms: int = 0
    user_agent: str = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
    viewport_width: int = 1366
    viewport_height: int = 768
    locale: str = "en-US"
    timezone_id: str = "Asia/Kolkata"
    default_timeout_ms: int = 30_000
    navigation_timeout_ms: int = 60_000


@dataclass(frozen=True)
class PlaybackSettings:
    rate: float = 1.0
    mute: bool = True
    video_max_seconds: int = 60 * 60 * 3
    stall_strikes_allowed: int = 3
    stall_window_seconds: float = 20.0
    progress_log_interval_seconds: float = 30.0
    poll_interval_seconds: float = 2.0


@dataclass(frozen=True)
class RetrySettings:
    max_attempts: int = 3
    base_backoff_seconds: float = 2.0
    max_backoff_seconds: float = 30.0
    jitter: float = 0.25  # ±25%


@dataclass(frozen=True)
class CircuitBreakerSettings:
    failure_threshold: int = 5
    reset_timeout_seconds: float = 60.0
    enabled: bool = True


@dataclass(frozen=True)
class HumanSettings:
    short_delay_range: Tuple[float, float] = (0.4, 1.2)
    medium_delay_range: Tuple[float, float] = (1.5, 3.5)
    long_delay_range: Tuple[float, float] = (4.0, 9.0)
    keepalive_interval_seconds: float = 25.0
    mouse_step_jitter_pixels: float = 12.0


@dataclass(frozen=True)
class LoggingSettings:
    level: str = "INFO"
    take_screenshots_on_error: bool = True
    verbose_dom_dump: bool = False
    file_max_bytes: int = 5 * 1024 * 1024
    file_backup_count: int = 5


@dataclass(frozen=True)
class PersistenceSettings:
    backup_count: int = 10
    schema_version: int = 2  # bumped from old flat layout
    reset_in_progress_on_startup: bool = True


# ---------------------------------------------------------------------------
# Top-level settings
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Settings:
    """Root configuration object passed everywhere via DI."""

    login_url: str = "https://www.cie.org.uk/login"
    dashboard_url: str = "https://www.cie.org.uk/my-courses"

    browser: BrowserSettings = field(default_factory=BrowserSettings)
    playback: PlaybackSettings = field(default_factory=PlaybackSettings)
    retry: RetrySettings = field(default_factory=RetrySettings)
    circuit: CircuitBreakerSettings = field(default_factory=CircuitBreakerSettings)
    human: HumanSettings = field(default_factory=HumanSettings)
    logging: LoggingSettings = field(default_factory=LoggingSettings)
    persistence: PersistenceSettings = field(default_factory=PersistenceSettings)

    interactive_login_timeout_seconds: int = 600

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------
    def __post_init__(self) -> None:
        if not self.login_url or not self.dashboard_url:
            raise ConfigurationError("login_url and dashboard_url must be set")
        if self.playback.rate <= 0 or self.playback.rate > 4:
            raise ConfigurationError(
                "playback.rate must be in (0, 4]",
                context={"rate": self.playback.rate},
            )
        if self.retry.max_attempts < 1:
            raise ConfigurationError("retry.max_attempts must be >= 1")
        if self.browser.viewport_width < 320 or self.browser.viewport_height < 240:
            raise ConfigurationError("Viewport too small")

    # ------------------------------------------------------------------
    # Factory + override helpers
    # ------------------------------------------------------------------
    @classmethod
    def from_env(cls) -> "Settings":
        """Build a ``Settings`` honouring ``COURSE_*`` env vars."""
        return cls(
            login_url=os.environ.get(
                "COURSE_LOGIN_URL", cls.__dataclass_fields__["login_url"].default
            ),
            dashboard_url=os.environ.get(
                "COURSE_DASHBOARD_URL", cls.__dataclass_fields__["dashboard_url"].default
            ),
            browser=BrowserSettings(
                headless=_env_bool("COURSE_HEADLESS", False),
                slow_mo_ms=_env_int("COURSE_SLOW_MO_MS", 0),
                user_agent=os.environ.get("COURSE_USER_AGENT", BrowserSettings.user_agent),
                viewport_width=_env_int("COURSE_VIEWPORT_W", 1366),
                viewport_height=_env_int("COURSE_VIEWPORT_H", 768),
                locale=os.environ.get("COURSE_LOCALE", "en-US"),
                timezone_id=os.environ.get("COURSE_TZ", "Asia/Kolkata"),
                default_timeout_ms=_env_int("COURSE_TIMEOUT_MS", 30_000),
                navigation_timeout_ms=_env_int("COURSE_NAV_TIMEOUT_MS", 60_000),
            ),
            playback=PlaybackSettings(
                rate=_env_float("COURSE_PLAYBACK_RATE", 1.0),
                mute=_env_bool("COURSE_MUTE", True),
                video_max_seconds=_env_int("COURSE_VIDEO_MAX_SECONDS", 60 * 60 * 3),
            ),
            retry=RetrySettings(
                max_attempts=_env_int("COURSE_RETRY_COUNT", 3),
                base_backoff_seconds=_env_float("COURSE_RETRY_BACKOFF", 2.0),
            ),
            circuit=CircuitBreakerSettings(
                failure_threshold=_env_int("COURSE_CIRCUIT_THRESHOLD", 5),
                reset_timeout_seconds=_env_float("COURSE_CIRCUIT_RESET_S", 60.0),
                enabled=_env_bool("COURSE_CIRCUIT_ENABLED", True),
            ),
            human=HumanSettings(
                keepalive_interval_seconds=_env_float("COURSE_KEEPALIVE_S", 25.0),
            ),
            logging=LoggingSettings(
                level=os.environ.get("COURSE_LOG_LEVEL", "INFO"),
                take_screenshots_on_error=_env_bool("COURSE_SCREENSHOTS", True),
                verbose_dom_dump=_env_bool("COURSE_DOM_DUMP", False),
            ),
        )

    def with_overrides(self, **kwargs: Any) -> "Settings":
        """Return a copy with top-level fields replaced."""
        return replace(self, **kwargs)

    # ------------------------------------------------------------------
    # Side-effect helper (kept here because settings are the obvious place)
    # ------------------------------------------------------------------
    @staticmethod
    def ensure_dirs() -> None:
        for d in (LOGS_DIR, SCREENSHOTS_DIR, STATE_BACKUPS_DIR):
            d.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Module-level helper
# ---------------------------------------------------------------------------
_cached: Settings | None = None


def get_settings(*, refresh: bool = False) -> Settings:
    """Return a process-wide ``Settings`` built from env (cached).

    Used at the CLI / app boundary.  Anything below the application
    layer should accept ``Settings`` via its constructor instead of
    calling this helper - that's what makes the code testable.
    """
    global _cached
    if _cached is None or refresh:
        _cached = Settings.from_env()
        Settings.ensure_dirs()
    return _cached
