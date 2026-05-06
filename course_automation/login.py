"""
login.py
========

Session management.

Strategy
--------
Course portals usually require a manual sign-in (with an MFA / captcha
sometimes). Instead of automating credentials, we:

    1. Launch a NORMAL (headed) browser the first time.
    2. Navigate to the login URL.
    3. Wait for the user to finish authenticating.
    4. Detect that we landed on the dashboard.
    5. Persist the browser's storage state to ``auth_state.json``.

On every subsequent run we just hand the saved storage state to a new
browser context, which restores all cookies / localStorage. If the
session has expired, we drop back to step 1.

Beginner notes - browser contexts
---------------------------------
A Playwright ``BrowserContext`` is roughly equivalent to a private
browsing window: it has its own cookies and storage, isolated from
other contexts. ``storage_state`` is JSON describing those cookies +
storage; saving and restoring it is how you "stay logged in" across
runs.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
)

from config import CONFIG, STORAGE_STATE_FILE
from logger import get_logger
from utils import take_screenshot

log = get_logger(__name__)


class SessionManager:
    """Owns the browser, its context and the auth state file."""

    def __init__(self, playwright: Playwright) -> None:
        self._pw = playwright
        self.browser: Optional[Browser] = None
        self.context: Optional[BrowserContext] = None

    # ------------------------------------------------------------------
    # Browser / context lifecycle
    # ------------------------------------------------------------------
    async def launch_browser(self) -> Browser:
        """Start Chromium with our preferred flags.

        Note on flags
        -------------
        We avoid the popular ``--disable-blink-features=AutomationControlled``
        trick because it edges into fingerprint spoofing.  We DO pass
        ``--mute-audio`` so the bot doesn't blare lecture audio while
        running headed.
        """
        log.info(
            "Launching Chromium (headless=%s, slow_mo=%dms)",
            CONFIG.headless,
            CONFIG.slow_mo_ms,
        )
        args = ["--mute-audio"]
        self.browser = await self._pw.chromium.launch(
            headless=CONFIG.headless,
            slow_mo=CONFIG.slow_mo_ms,
            args=args,
        )
        return self.browser

    async def _new_context(self, *, with_storage: bool) -> BrowserContext:
        assert self.browser is not None, "launch_browser() must run first"
        kwargs: dict = {
            "viewport": {
                "width": CONFIG.viewport_width,
                "height": CONFIG.viewport_height,
            },
            "user_agent": CONFIG.user_agent,
            "locale": CONFIG.locale,
            "timezone_id": CONFIG.timezone_id,
        }
        if with_storage and STORAGE_STATE_FILE.exists():
            kwargs["storage_state"] = str(STORAGE_STATE_FILE)
            log.info("Restoring saved storage state from %s", STORAGE_STATE_FILE)
        ctx = await self.browser.new_context(**kwargs)
        ctx.set_default_timeout(CONFIG.default_timeout_ms)
        ctx.set_default_navigation_timeout(CONFIG.navigation_timeout_ms)
        return ctx

    async def close(self) -> None:
        """Tear down the context and browser."""
        if self.context is not None:
            try:
                await self.context.close()
            except Exception as exc:  # noqa: BLE001
                log.debug("Context close raised: %s", exc)
        if self.browser is not None:
            try:
                await self.browser.close()
            except Exception as exc:  # noqa: BLE001
                log.debug("Browser close raised: %s", exc)

    # ------------------------------------------------------------------
    # Authentication flow
    # ------------------------------------------------------------------
    async def ensure_logged_in(self) -> Page:
        """Return a Page that is authenticated to the portal.

        Flow:
            * Try to reuse saved storage state.
            * If we land on the login page (or a 401), trigger the
              interactive login flow.
        """
        if self.browser is None:
            await self.launch_browser()

        self.context = await self._new_context(with_storage=True)
        page = await self.context.new_page()

        await page.goto(CONFIG.dashboard_url, wait_until="domcontentloaded")

        if await self._is_logged_in(page):
            log.info("Existing session is valid - skipping login")
            return page

        log.warning("Session missing or expired - launching interactive login")
        await page.close()
        await self.context.close()

        # Re-open WITHOUT the stale storage state so cookies don't fight
        # the user's manual login.
        self.context = await self._new_context(with_storage=False)
        page = await self.context.new_page()
        await self._interactive_login(page)
        return page

    async def _is_logged_in(self, page: Page) -> bool:
        """Heuristic check for "the user is signed in".

        We look for a few common signals:
            * The current URL is the dashboard (and not redirected to login).
            * There is no obvious "Sign in" / "Login" button visible.
        """
        try:
            await page.wait_for_load_state(
                "domcontentloaded", timeout=CONFIG.navigation_timeout_ms
            )
        except PlaywrightTimeoutError:
            return False

        url = page.url.lower()
        if "login" in url or "signin" in url or "auth" in url:
            return False

        # If a "Logout" link / "My account" button is visible we're in.
        for selector in (
            'a:has-text("Logout")',
            'a:has-text("Sign out")',
            'button:has-text("Sign out")',
            '[data-testid="user-menu"]',
            'a:has-text("My profile")',
        ):
            try:
                if await page.locator(selector).count() > 0:
                    return True
            except Exception:  # noqa: BLE001
                continue

        # Conversely, if a clearly-login button is visible, we're out.
        for selector in (
            'button:has-text("Sign in")',
            'a:has-text("Sign in")',
            'button:has-text("Log in")',
            'a:has-text("Log in")',
            'input[type="password"]',
        ):
            try:
                if await page.locator(selector).count() > 0:
                    return False
            except Exception:  # noqa: BLE001
                continue

        # No definitive signal - assume logged in (the navigator will
        # double-check by looking for module cards).
        return True

    async def _interactive_login(self, page: Page) -> None:
        """Open the login page and wait for the user to finish.

        We poll ``_is_logged_in`` every few seconds and time out after
        ten minutes so the bot can't hang forever.
        """
        await page.goto(CONFIG.login_url, wait_until="domcontentloaded")

        log.info("=" * 70)
        log.info("INTERACTIVE LOGIN REQUIRED")
        log.info("Please complete the sign-in in the browser window.")
        log.info("The bot will resume automatically once it detects you")
        log.info("have reached the dashboard. (Timeout: 10 minutes)")
        log.info("=" * 70)

        deadline = asyncio.get_event_loop().time() + 600  # 10 minutes
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(3)
            url = page.url.lower()
            if "login" in url or "signin" in url:
                continue
            if await self._is_logged_in(page):
                break
        else:
            await take_screenshot(page, "login_timeout")
            raise TimeoutError(
                "Manual login did not complete within 10 minutes"
            )

        # Persist storage so future runs skip this whole song-and-dance.
        assert self.context is not None
        STORAGE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        await self.context.storage_state(path=str(STORAGE_STATE_FILE))
        log.info("Authenticated session saved to %s", STORAGE_STATE_FILE)

        # Navigate to the dashboard so the navigator can take over.
        await page.goto(CONFIG.dashboard_url, wait_until="domcontentloaded")
