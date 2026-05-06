"""
core.exceptions
===============

Domain-specific exception hierarchy.

A consistent exception hierarchy is one of the cheapest investments in
maintainability you can make:

* every layer can raise *meaningful* exceptions instead of leaking
  Playwright internals to the caller,
* middleware (retry, circuit breaker) can decide what to retry vs. what
  to surface based on the class,
* tests can assert on specific subclasses.

Hierarchy::

    CourseAutomationError
    ├── ConfigurationError
    ├── BrowserError
    │   ├── BrowserSessionExpiredError
    │   └── LoginRequiredError
    ├── SelectorNotFoundError
    ├── VideoError
    │   ├── VideoNotFoundError
    │   ├── VideoStalledError
    │   └── VideoTimeoutError
    ├── PersistenceError
    ├── WorkflowError
    └── CircuitOpenError
"""

from __future__ import annotations

from typing import Any, Optional


class CourseAutomationError(Exception):
    """Root of the project's exception tree.

    Every exception raised by code we own should descend from this so a
    caller can catch *all* of them with one ``except``.
    """

    def __init__(self, message: str = "", *, context: Optional[dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.context = dict(context or {})

    def __str__(self) -> str:  # pragma: no cover - cosmetic
        base = super().__str__()
        if not self.context:
            return base
        ctx = ", ".join(f"{k}={v!r}" for k, v in self.context.items())
        return f"{base} [{ctx}]"


class ConfigurationError(CourseAutomationError):
    """The bot was started with invalid or missing configuration."""


# ---------------------------------------------------------------------------
# Browser / session
# ---------------------------------------------------------------------------
class BrowserError(CourseAutomationError):
    """Anything that goes wrong with the browser layer."""


class BrowserSessionExpiredError(BrowserError):
    """Saved storage state no longer authenticates the user."""


class LoginRequiredError(BrowserError):
    """Manual interactive login is needed but couldn't be completed."""


# ---------------------------------------------------------------------------
# Selectors
# ---------------------------------------------------------------------------
class SelectorNotFoundError(CourseAutomationError):
    """All registered strategies for a SelectorIntent failed to match."""


# ---------------------------------------------------------------------------
# Video playback
# ---------------------------------------------------------------------------
class VideoError(CourseAutomationError):
    """Anything that goes wrong with the HTML5 video player."""


class VideoNotFoundError(VideoError):
    """No <video> element on the page or in any frame."""


class VideoStalledError(VideoError):
    """Playback froze and we couldn't recover."""


class VideoTimeoutError(VideoError):
    """The hard time ceiling expired before the video reported ``ended``."""


# ---------------------------------------------------------------------------
# Persistence / workflows
# ---------------------------------------------------------------------------
class PersistenceError(CourseAutomationError):
    """Reading or writing the progress repository failed."""


class WorkflowError(CourseAutomationError):
    """A high-level workflow step couldn't complete."""


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------
class CircuitOpenError(CourseAutomationError):
    """The circuit breaker is open - calls are short-circuited."""
