"""
navigator.py
============

Walks through the course portal's modules and lectures and drives the
``video_handler`` for each one.

Mental model
------------
A course portal is roughly::

    Dashboard
        Module A
            Lecture A1   <-- has a video, may be marked completed
            Lecture A2
            ...
        Module B
            Lecture B1
            ...

We try to be defensive about the actual HTML: portal redesigns happen
all the time, so the navigator only relies on hand-tuned selector lists
in ``config.py``. If a particular selector returns nothing, we fall
through to the next candidate.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from typing import List, Optional
from urllib.parse import urljoin

from playwright.async_api import (
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
)

from config import CONFIG
from human_behavior import (
    hover_and_click,
    long_pause,
    medium_pause,
    random_scroll,
    short_pause,
)
from logger import get_logger
from progress_tracker import (
    ProgressTracker,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_IN_PROGRESS,
)
from utils import (
    find_first_locator,
    inspect_dom,
    screenshot_on_error,
    take_screenshot,
)
from video_handler import (
    click_mark_complete,
    click_next_lecture,
    play_video_on_page,
)

log = get_logger(__name__)


# ---------------------------------------------------------------------------
# Domain objects
# ---------------------------------------------------------------------------
@dataclass
class ModuleEntry:
    id: str
    title: str
    url: str


@dataclass
class LectureEntry:
    id: str
    title: str
    url: str
    completed: bool


def _stable_id(*parts: str) -> str:
    """Generate a deterministic id from arbitrary strings.

    Why a hash and not the URL?  URLs sometimes carry session-dependent
    query parameters that change every time. Hashing the title + path
    gives us a stable id we can safely use as a JSON key.
    """
    joined = "||".join(p.strip().lower() for p in parts if p)
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Navigator
# ---------------------------------------------------------------------------
class CourseNavigator:
    def __init__(self, page: Page, tracker: ProgressTracker) -> None:
        self.page = page
        self.tracker = tracker

    # ------------------------------------------------------------------
    # Module discovery
    # ------------------------------------------------------------------
    async def discover_modules(self) -> List[ModuleEntry]:
        """Return all modules visible on the dashboard."""
        log.info("Navigating to dashboard: %s", CONFIG.dashboard_url)
        await self.page.goto(CONFIG.dashboard_url, wait_until="domcontentloaded")
        await medium_pause()
        await random_scroll(self.page)

        loc = await find_first_locator(
            self.page, CONFIG.module_card_selectors, timeout_ms=8000
        )
        if loc is None:
            await take_screenshot(self.page, "no_modules_found")
            if CONFIG.verbose_dom_dump:
                log.debug("DOM outline:\n%s", await inspect_dom(self.page))
            raise RuntimeError(
                "Could not find any module cards on the dashboard. "
                "Update CONFIG.module_card_selectors."
            )

        count = await loc.count()
        log.info("Found %d module candidates", count)

        modules: List[ModuleEntry] = []
        for i in range(count):
            card = loc.nth(i)
            try:
                title = (await card.inner_text(timeout=2000)).strip().splitlines()[0]
            except Exception:  # noqa: BLE001
                title = f"Module {i + 1}"
            href = await self._extract_href(card)
            if not href:
                log.debug("Skipping module %d - no href", i)
                continue
            full_url = urljoin(self.page.url, href)
            mod_id = _stable_id(title, full_url)
            modules.append(ModuleEntry(id=mod_id, title=title, url=full_url))
            self.tracker.upsert_module(mod_id, title, full_url)

        log.info("Resolved %d modules with usable URLs", len(modules))
        return modules

    # ------------------------------------------------------------------
    # Lecture discovery
    # ------------------------------------------------------------------
    async def discover_lectures(self, module: ModuleEntry) -> List[LectureEntry]:
        """Open the module page and enumerate its lectures."""
        log.info("Opening module: %s", module.title)
        await self.page.goto(module.url, wait_until="domcontentloaded")
        await medium_pause()
        await random_scroll(self.page)

        loc = await find_first_locator(
            self.page, CONFIG.lecture_card_selectors, timeout_ms=8000
        )
        if loc is None:
            await take_screenshot(self.page, f"no_lectures_{module.id}")
            log.warning("No lectures found in module %s", module.title)
            return []

        count = await loc.count()
        lectures: List[LectureEntry] = []
        for i in range(count):
            card = loc.nth(i)
            try:
                title = (await card.inner_text(timeout=2000)).strip().splitlines()[0]
            except Exception:  # noqa: BLE001
                title = f"Lecture {i + 1}"
            href = await self._extract_href(card)
            if not href:
                continue
            full_url = urljoin(self.page.url, href)
            lec_id = _stable_id(title, full_url)
            completed = await self._looks_completed(card)
            lectures.append(
                LectureEntry(
                    id=lec_id, title=title, url=full_url, completed=completed
                )
            )
            self.tracker.upsert_lecture(module.id, lec_id, title, full_url)
            if completed:
                self.tracker.mark_status(module.id, lec_id, STATUS_COMPLETED)

        log.info(
            "Module '%s' has %d lectures (%d already completed)",
            module.title,
            len(lectures),
            sum(1 for l in lectures if l.completed),
        )
        return lectures

    # ------------------------------------------------------------------
    # Per-lecture orchestration
    # ------------------------------------------------------------------
    async def process_lecture(
        self, module: ModuleEntry, lecture: LectureEntry
    ) -> bool:
        """Open ``lecture``, play its video, mark it complete.

        Returns True on success.
        """
        log_ctx = log.bind(module_name=module.title, lecture_name=lecture.title)
        if self.tracker.is_completed(module.id, lecture.id):
            log_ctx.info("Skipping - already completed")
            return True

        self.tracker.mark_status(module.id, lecture.id, STATUS_IN_PROGRESS)

        try:
            async with screenshot_on_error(self.page, f"lecture_{lecture.id}"):
                log_ctx.info("Opening lecture: %s", lecture.url)
                await self.page.goto(lecture.url, wait_until="domcontentloaded")
                await medium_pause()
                await random_scroll(self.page, max_steps=2)

                await play_video_on_page(self.page, log_ctx=log_ctx)

                await short_pause()
                await click_mark_complete(self.page, log_ctx)

                self.tracker.mark_status(
                    module.id, lecture.id, STATUS_COMPLETED
                )
                log_ctx.info("Lecture completed successfully")
                return True
        except Exception as exc:  # noqa: BLE001
            log_ctx.error("Lecture failed: %s", exc, exc_info=True)
            self.tracker.mark_status(
                module.id, lecture.id, STATUS_FAILED, error=str(exc)
            )
            return False

    async def process_module(self, module: ModuleEntry) -> None:
        lectures = await self.discover_lectures(module)
        if not lectures:
            return

        for i, lecture in enumerate(lectures):
            ok = await self.process_lecture(module, lecture)
            if not ok:
                log.warning(
                    "Continuing past failed lecture '%s' to keep momentum",
                    lecture.title,
                )
                # Re-navigate to the module page; the failed lecture may
                # have left us on a half-broken view.
                try:
                    await self.page.goto(
                        module.url, wait_until="domcontentloaded"
                    )
                except PlaywrightTimeoutError:
                    pass
                continue

            # Try the in-page "Next lecture" button first; it's faster
            # and avoids re-listing the module page.
            if i < len(lectures) - 1:
                used_next = await click_next_lecture(self.page, log)
                if not used_next:
                    await self.page.goto(
                        module.url, wait_until="domcontentloaded"
                    )
            await medium_pause()

    async def process_all(self) -> None:
        """Top-level entry point: walk every module sequentially."""
        modules = await self.discover_modules()
        if not modules:
            log.error("No modules to process - exiting")
            return
        for module in modules:
            log.info("=" * 70)
            log.info("Module: %s", module.title)
            log.info("=" * 70)
            try:
                await self.process_module(module)
            except Exception as exc:  # noqa: BLE001
                log.error(
                    "Module '%s' aborted due to error: %s",
                    module.title,
                    exc,
                    exc_info=True,
                )
                await take_screenshot(self.page, f"module_failed_{module.id}")
            await long_pause()
        log.info("Run finished. %s", self.tracker.summary())

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    async def _extract_href(self, card: Locator) -> Optional[str]:
        """Return the href the card links to, even if it's not an <a>."""
        try:
            tag = await card.evaluate("el => el.tagName.toLowerCase()")
        except Exception:  # noqa: BLE001
            tag = ""
        if tag == "a":
            return await card.get_attribute("href")
        # Look for the first descendant <a>.
        try:
            inner = card.locator("a").first
            if await inner.count() > 0:
                return await inner.get_attribute("href")
        except Exception:  # noqa: BLE001
            pass
        # Some portals store the URL in data-* attrs.
        for attr in ("data-href", "data-url", "data-target"):
            try:
                val = await card.get_attribute(attr)
            except Exception:  # noqa: BLE001
                val = None
            if val:
                return val
        return None

    async def _looks_completed(self, card: Locator) -> bool:
        """Heuristic: does this lecture card already show a 'completed' marker?"""
        for selector in CONFIG.completed_marker_selectors:
            try:
                if await card.locator(selector).count() > 0:
                    return True
            except Exception:  # noqa: BLE001
                continue
        try:
            text = (await card.inner_text(timeout=1000)).lower()
            if "completed" in text or "✓" in text:
                return True
        except Exception:  # noqa: BLE001
            pass
        return False
