"""
workflows.navigation
====================

Discover modules + lectures using the abstract ``SelectorEngine``.

Notable changes vs. the old ``navigator.py``
--------------------------------------------
* Selectors come exclusively through the engine - no hand-rolled
  ``locator(...)`` calls in this file.
* The navigator returns ``Module`` / ``Lecture`` domain entities (from
  ``core.domain``) rather than ad-hoc dataclasses, so the rest of the
  pipeline is type-stable.
* No persistence calls in here: the navigator just observes the DOM.
  ``LectureWorkflow`` is responsible for upserting into the repository.
"""

from __future__ import annotations

from typing import List, Optional
from urllib.parse import urljoin

from playwright.async_api import Locator

from config.selectors import SelectorIntent
from config.settings import Settings
from core.domain import Lecture, LectureStatus, Module, stable_id
from core.exceptions import SelectorNotFoundError
from core.protocols import SelectorEngineProtocol
from humanization.delays import medium_pause
from humanization.pointer import random_scroll
from infrastructure.browser import BrowserSession
from infrastructure.logging_setup import get_logger

log = get_logger("workflows.navigation")


class NavigationWorkflow:
    def __init__(
        self,
        session: BrowserSession,
        settings: Settings,
        selectors: SelectorEngineProtocol,
    ) -> None:
        self._session = session
        self._settings = settings
        self._selectors = selectors

    # ------------------------------------------------------------------
    # Module discovery
    # ------------------------------------------------------------------
    async def discover_modules(self) -> List[Module]:
        page = self._session.page
        log.info("Navigating to dashboard: %s", self._settings.dashboard_url)
        await page.goto(self._settings.dashboard_url, wait_until="domcontentloaded")
        await medium_pause(self._settings.human)
        await self._dismiss_cookie_banner()
        await random_scroll(page)

        try:
            loc = await self._selectors.resolve_required(
                page, SelectorIntent.MODULE_CARDS, timeout_ms=8000
            )
        except SelectorNotFoundError:
            await self._session.screenshot("no_modules_found")
            raise

        count = await loc.count()
        log.info("Found %d module candidates", count)

        modules: List[Module] = []
        for i in range(count):
            card = loc.nth(i)
            title = await self._read_card_title(card, fallback=f"Module {i + 1}")
            href = await self._extract_href(card)
            if not href:
                log.debug("Skipping module %d (%r) - no href", i, title)
                continue
            full_url = urljoin(page.url, href)
            modules.append(
                Module(id=stable_id(title, full_url), title=title, url=full_url)
            )
        log.info("Resolved %d modules with usable URLs", len(modules))
        return modules

    # ------------------------------------------------------------------
    # Lecture discovery
    # ------------------------------------------------------------------
    async def discover_lectures(self, module: Module) -> List[Lecture]:
        page = self._session.page
        log.info("Opening module: %s", module.title)
        await page.goto(module.url, wait_until="domcontentloaded")
        await medium_pause(self._settings.human)
        await self._dismiss_cookie_banner()
        await random_scroll(page)

        loc = await self._selectors.resolve(
            page, SelectorIntent.LECTURE_CARDS, timeout_ms=8000
        )
        if loc is None:
            await self._session.screenshot(f"no_lectures_{module.id}")
            log.warning("No lectures found in module %s", module.title)
            return []

        count = await loc.count()
        lectures: List[Lecture] = []
        for i in range(count):
            card = loc.nth(i)
            title = await self._read_card_title(card, fallback=f"Lecture {i + 1}")
            href = await self._extract_href(card)
            if not href:
                continue
            full_url = urljoin(page.url, href)
            lec = Lecture(
                id=stable_id(title, full_url),
                title=title,
                url=full_url,
            )
            if await self._looks_completed(card):
                lec.status = LectureStatus.COMPLETED
            lectures.append(lec)

        log.info(
            "Module %r exposes %d lectures (%d already marked completed)",
            module.title,
            len(lectures),
            sum(1 for l in lectures if l.status == LectureStatus.COMPLETED),
        )
        return lectures

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    async def _read_card_title(self, card: Locator, *, fallback: str) -> str:
        try:
            text = await card.inner_text(timeout=2000)
        except Exception:  # noqa: BLE001
            return fallback
        first_line = text.strip().splitlines()[0] if text.strip() else ""
        return first_line or fallback

    async def _extract_href(self, card: Locator) -> Optional[str]:
        try:
            tag = await card.evaluate("el => el.tagName.toLowerCase()")
        except Exception:  # noqa: BLE001
            tag = ""
        if tag == "a":
            return await card.get_attribute("href")
        try:
            inner = card.locator("a").first
            if await inner.count() > 0:
                return await inner.get_attribute("href")
        except Exception:  # noqa: BLE001
            pass
        for attr in ("data-href", "data-url", "data-target"):
            try:
                val = await card.get_attribute(attr)
            except Exception:  # noqa: BLE001
                val = None
            if val:
                return val
        return None

    async def _looks_completed(self, card: Locator) -> bool:
        loc = await self._selectors.resolve(
            card, SelectorIntent.COMPLETED_INDICATOR, timeout_ms=400
        )
        return loc is not None

    async def _dismiss_cookie_banner(self) -> None:
        try:
            loc = await self._selectors.resolve(
                self._session.page,
                SelectorIntent.COOKIE_BANNER,
                timeout_ms=600,
            )
        except Exception:  # noqa: BLE001
            return
        if loc is None:
            return
        try:
            await loc.first.click(timeout=1500)
            log.info("Dismissed cookie banner")
        except Exception as exc:  # noqa: BLE001
            log.debug("Cookie banner click skipped: %s", exc)
