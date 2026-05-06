"""
humanization.keepalive
======================

A small concurrent task that wiggles the mouse and taps Shift while the
video plays, defeating naive idle-detection (e.g. "user has not moved
their mouse for 5 minutes - pause playback").

Idiomatic usage::

    async with KeepAliveWatchdog(page, settings.human).running():
        await play_video()

The context manager guarantees the task is cancelled even if the
wrapped block raises.
"""

from __future__ import annotations

import asyncio
import logging
import random
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from playwright.async_api import Page

from config.settings import HumanSettings

_log = logging.getLogger("course_automation.humanization.keepalive")


class KeepAliveWatchdog:
    def __init__(
        self,
        page: Page,
        settings: HumanSettings,
        *,
        viewport: Optional[tuple[int, int]] = None,
    ) -> None:
        self._page = page
        self._settings = settings
        self._stop = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        # Default viewport is read from the page if not supplied; the
        # mouse coordinates are best-effort, not page-bounded clicks.
        if viewport is None:
            size = page.viewport_size
            viewport = (
                int(size["width"]) if size else 1280,
                int(size["height"]) if size else 720,
            )
        self._viewport = viewport

    # ------------------------------------------------------------------
    @asynccontextmanager
    async def running(self) -> AsyncIterator["KeepAliveWatchdog"]:
        """Start the watchdog for the duration of the ``async with`` block."""
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="keepalive")
        try:
            yield self
        finally:
            self._stop.set()
            if self._task is not None:
                try:
                    await asyncio.wait_for(self._task, timeout=5)
                except asyncio.TimeoutError:
                    self._task.cancel()
                except asyncio.CancelledError:
                    pass

    # ------------------------------------------------------------------
    async def _run(self) -> None:
        _log.debug("Keep-alive watchdog started")
        vw, vh = self._viewport
        try:
            while not self._stop.is_set():
                try:
                    x = vw / 2 + random.uniform(-100, 100)
                    y = vh / 2 + random.uniform(-100, 100)
                    await self._page.mouse.move(x, y, steps=random.randint(3, 8))
                    if random.random() < 0.25:
                        await self._page.keyboard.press("Shift")
                except Exception as exc:  # noqa: BLE001
                    _log.debug("Keep-alive nudge skipped: %s", exc)

                try:
                    await asyncio.wait_for(
                        self._stop.wait(),
                        timeout=self._settings.keepalive_interval_seconds,
                    )
                except asyncio.TimeoutError:
                    continue
        finally:
            _log.debug("Keep-alive watchdog stopped")
