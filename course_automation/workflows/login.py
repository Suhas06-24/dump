"""
workflows.login
===============

Manual-login-once with persistent storage state reuse.

Strategy
--------
1. Open the saved storage state (``auth_state.json``) and navigate to
   the dashboard.
2. If that succeeds (no login indicators, dashboard URL stable) - we're
   in.
3. Otherwise, drop the saved state, open the login page, poll until the
   user finishes signing in, then snapshot the fresh storage state.

Heuristic checks for "logged-in" use the ``SelectorEngine`` against the
``LOGGED_IN_INDICATOR`` and ``LOGIN_FORM_INDICATOR`` intents in
``config.selectors``. To support a new portal, just add strategies to
those intents - no code change here.
"""

from __future__ import annotations

import asyncio

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from config.selectors import SelectorIntent
from config.settings import Settings
from core.exceptions import LoginRequiredError
from core.protocols import SelectorEngineProtocol
from infrastructure.browser import BrowserSession
from infrastructure.logging_setup import get_logger

log = get_logger("workflows.login")


class LoginWorkflow:
    def __init__(
        self,
        session: BrowserSession,
        settings: Settings,
        selector_engine: SelectorEngineProtocol,
    ) -> None:
        self._session = session
        self._settings = settings
        self._selectors = selector_engine

    # ------------------------------------------------------------------
    async def ensure_logged_in(self) -> None:
        """Block until the bot is on the authenticated dashboard."""
        page = self._session.page

        await self._goto(self._settings.dashboard_url)
        if await self._is_logged_in():
            log.info("Existing session is valid - skipping login")
            return

        log.warning("Saved session missing or expired - launching interactive login")
        await self._session.reset_context(with_storage=False)
        await self._goto(self._settings.login_url)
        await self._wait_for_user_login()

        await self._session.save_storage_state()
        await self._goto(self._settings.dashboard_url)

    # ------------------------------------------------------------------
    async def _is_logged_in(self) -> bool:
        page = self._session.page
        try:
            await page.wait_for_load_state(
                "domcontentloaded",
                timeout=self._settings.browser.navigation_timeout_ms,
            )
        except PlaywrightTimeoutError:
            return False

        url = page.url.lower()
        if any(token in url for token in ("login", "signin", "auth")):
            return False

        if await self._selectors.resolve(
            page, SelectorIntent.LOGGED_IN_INDICATOR, timeout_ms=1500
        ) is not None:
            return True

        if await self._selectors.resolve(
            page, SelectorIntent.LOGIN_FORM_INDICATOR, timeout_ms=1500
        ) is not None:
            return False

        # Ambiguous - assume logged in; the navigator will catch us if not.
        return True

    async def _wait_for_user_login(self) -> None:
        log.info("=" * 70)
        log.info("INTERACTIVE LOGIN REQUIRED")
        log.info("Sign in in the open browser window.  The bot will resume")
        log.info("automatically once it detects you've reached the dashboard.")
        log.info("Timeout: %d seconds", self._settings.interactive_login_timeout_seconds)
        log.info("=" * 70)

        deadline = asyncio.get_event_loop().time() + self._settings.interactive_login_timeout_seconds
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(3)
            url = self._session.page.url.lower()
            if "login" in url or "signin" in url:
                continue
            if await self._is_logged_in():
                return
        await self._session.screenshot("login_timeout")
        raise LoginRequiredError(
            "Manual login did not complete within the timeout",
            context={"timeout_s": self._settings.interactive_login_timeout_seconds},
        )

    async def _goto(self, url: str) -> None:
        try:
            await self._session.page.goto(url, wait_until="domcontentloaded")
        except PlaywrightTimeoutError as exc:
            log.warning("goto(%s) timed out: %s", url, exc)
