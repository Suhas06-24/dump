"""
infrastructure.browser
======================

``BrowserSession`` - a thin, opinionated wrapper around Playwright's
``Browser`` + ``BrowserContext`` + ``Page`` so that:

* every other module gets a single object to inject (instead of three);
* lifecycle is managed via ``async with`` so we never leak Chromium
  processes;
* common tasks (screenshot, frame search, storage state save/restore)
  live in one place.

Beginner notes
--------------
* ``Browser``           - a Chromium process.
* ``BrowserContext``    - "a private window" with isolated cookies /
                          localStorage.
* ``Page``              - a tab inside a context.

Saving the context's storage state to a JSON file and re-using it on
the next launch is how we "stay logged in" across runs.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional

from playwright.async_api import (
    Browser,
    BrowserContext,
    Frame,
    Page,
    Playwright,
)

from config.settings import (
    SCREENSHOTS_DIR,
    STORAGE_STATE_FILE,
    Settings,
)
from core.exceptions import BrowserError
from infrastructure.logging_setup import get_logger

log = get_logger("infrastructure.browser")


def _safe_filename(text: str, max_len: int = 80) -> str:
    import re

    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("._")
    return (cleaned[:max_len] or "unnamed").lower()


class BrowserSession:
    """Owns the Playwright browser lifecycle.

    Idiomatic usage::

        async with BrowserSession(pw, settings) as session:
            page = session.page
            ...
    """

    def __init__(self, playwright: Playwright, settings: Settings) -> None:
        self._pw = playwright
        self._settings = settings
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def __aenter__(self) -> "BrowserSession":
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001
        await self.close()

    async def start(self) -> None:
        if self._browser is not None:
            return
        b = self._settings.browser
        log.info(
            "Launching Chromium (headless=%s, slow_mo=%dms)",
            b.headless,
            b.slow_mo_ms,
        )
        self._browser = await self._pw.chromium.launch(
            headless=b.headless,
            slow_mo=b.slow_mo_ms,
            args=["--mute-audio"],
        )
        await self._open_context(with_storage=STORAGE_STATE_FILE.exists())

    async def close(self) -> None:
        for closer, name in (
            (self._context, "context"),
            (self._browser, "browser"),
        ):
            if closer is None:
                continue
            try:
                await closer.close()
            except Exception as exc:  # noqa: BLE001
                log.debug("Error closing %s: %s", name, exc)
        self._page = None
        self._context = None
        self._browser = None

    # ------------------------------------------------------------------
    # Context management
    # ------------------------------------------------------------------
    async def _open_context(self, *, with_storage: bool) -> None:
        if self._browser is None:
            raise BrowserError("Browser not started")
        b = self._settings.browser
        kwargs: dict = {
            "viewport": {"width": b.viewport_width, "height": b.viewport_height},
            "user_agent": b.user_agent,
            "locale": b.locale,
            "timezone_id": b.timezone_id,
        }
        if with_storage and STORAGE_STATE_FILE.exists():
            kwargs["storage_state"] = str(STORAGE_STATE_FILE)
            log.info("Restoring saved storage state from %s", STORAGE_STATE_FILE)

        # Close existing context before opening a fresh one.
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:  # noqa: BLE001
                pass

        self._context = await self._browser.new_context(**kwargs)
        self._context.set_default_timeout(b.default_timeout_ms)
        self._context.set_default_navigation_timeout(b.navigation_timeout_ms)
        self._page = await self._context.new_page()

    async def reset_context(self, *, with_storage: bool = False) -> None:
        """Discard the current context and open a clean one.

        Used after the saved auth state turns out to be expired.
        """
        log.info("Resetting browser context (with_storage=%s)", with_storage)
        await self._open_context(with_storage=with_storage)

    async def save_storage_state(self) -> Path:
        if self._context is None:
            raise BrowserError("No active context to snapshot")
        STORAGE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        await self._context.storage_state(path=str(STORAGE_STATE_FILE))
        log.info("Saved storage state to %s", STORAGE_STATE_FILE)
        return STORAGE_STATE_FILE

    # ------------------------------------------------------------------
    # Accessors
    # ------------------------------------------------------------------
    @property
    def page(self) -> Page:
        if self._page is None:
            raise BrowserError("Session not started")
        return self._page

    @property
    def context(self) -> BrowserContext:
        if self._context is None:
            raise BrowserError("Session not started")
        return self._context

    # ------------------------------------------------------------------
    # Convenience
    # ------------------------------------------------------------------
    async def screenshot(self, label: str) -> Optional[Path]:
        """Take a full-page screenshot.  Never raises."""
        if not self._settings.logging.take_screenshots_on_error:
            return None
        if self._page is None:
            return None
        try:
            SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            target = SCREENSHOTS_DIR / f"{ts}_{_safe_filename(label)}.png"
            await self._page.screenshot(path=str(target), full_page=True)
            log.info("Captured screenshot: %s", target)
            return target
        except Exception as exc:  # noqa: BLE001
            log.warning("Screenshot %r failed: %s", label, exc)
            return None

    def all_frames(self) -> list[Frame]:
        """Return every frame currently attached to the page (incl. main)."""
        if self._page is None:
            return []
        return list(self._page.frames)
