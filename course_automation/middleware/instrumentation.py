"""
middleware.instrumentation
==========================

Cross-cutting helpers that watch what's happening rather than change
control flow.

Currently exposes:

* ``screenshot_on_error``  - async context manager that captures a full
                             page screenshot if the wrapped block raises.
* ``timed``                - async context manager that logs how long a
                             named block took.

These are deliberately tiny - real APMs (Datadog, Sentry, ...) hook in
via the ``EventBus`` instead of patching this module.
"""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

_log = logging.getLogger("course_automation.middleware.instrumentation")


@asynccontextmanager
async def screenshot_on_error(
    session: Optional[object],
    label: str,
) -> AsyncIterator[None]:
    """Capture a screenshot via ``session.screenshot(label)`` on exception.

    ``session`` should expose ``async def screenshot(self, label: str)``
    (i.e. our ``BrowserSession`` object).  We accept a duck-typed
    ``object`` so this helper has no hard dependency on infrastructure.
    """
    try:
        yield
    except Exception:
        if session is not None:
            try:
                # Type checker can't see this method on ``object`` - it's
                # intentional duck typing.
                await session.screenshot(f"error_{label}")  # type: ignore[attr-defined]
            except Exception as exc:  # noqa: BLE001
                _log.warning(
                    "Could not capture error screenshot for %r: %s", label, exc
                )
        raise


@asynccontextmanager
async def timed(label: str, *, level: int = logging.INFO) -> AsyncIterator[None]:
    """Log how long the wrapped block took at ``level``."""
    start = time.monotonic()
    try:
        yield
    finally:
        elapsed = time.monotonic() - start
        _log.log(level, "[timing] %s took %.2fs", label, elapsed)
