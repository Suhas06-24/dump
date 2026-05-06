"""
utils.py
========

Cross-cutting helpers used by every other module.

Contents
--------
1. ``async_retry``             - retry decorator for async functions.
2. ``screenshot_on_error``     - context manager that captures a screenshot
                                 if the wrapped block raises.
3. ``find_first_locator``      - try a list of selectors in order and
                                 return the first one that matches.
4. ``safe_filename``           - sanitise arbitrary text into something we
                                 can put on disk.
5. ``inspect_dom``             - dump page outline for debugging.

Beginner notes - asyncio
------------------------
``asyncio`` lets a single Python thread juggle many I/O-bound tasks
without using OS threads. Anything ``async def`` is a coroutine; you
``await`` it to pause until it's done. Playwright's async API is built on
this, which is why most of our code is sprinkled with ``await``.
"""

from __future__ import annotations

import asyncio
import functools
import re
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import (
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Optional,
    TypeVar,
)

from playwright.async_api import (
    Error as PlaywrightError,
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
)

from config import CONFIG, SCREENSHOTS_DIR
from logger import get_logger

log = get_logger(__name__)

T = TypeVar("T")


# ---------------------------------------------------------------------------
# Retry decorator
# ---------------------------------------------------------------------------
def async_retry(
    *,
    attempts: Optional[int] = None,
    backoff: Optional[float] = None,
    exceptions: tuple[type[BaseException], ...] = (
        PlaywrightTimeoutError,
        PlaywrightError,
        AssertionError,
    ),
) -> Callable[[Callable[..., Awaitable[T]]], Callable[..., Awaitable[T]]]:
    """Decorator that retries an async function with exponential backoff.

    Example::

        @async_retry(attempts=3)
        async def open_lecture(...): ...

    The decorator preserves the wrapped function's name / docstring via
    ``functools.wraps`` so introspection still works.
    """

    def decorator(func: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> T:
            n = attempts if attempts is not None else CONFIG.retry_count
            base = backoff if backoff is not None else CONFIG.retry_backoff_seconds
            last_exc: BaseException | None = None
            for attempt in range(1, n + 1):
                try:
                    return await func(*args, **kwargs)
                except exceptions as exc:
                    last_exc = exc
                    if attempt >= n:
                        log.error(
                            "%s failed after %d attempts: %s",
                            func.__name__,
                            n,
                            exc,
                        )
                        raise
                    sleep_for = base * (2 ** (attempt - 1))
                    log.warning(
                        "%s attempt %d/%d failed (%s); retrying in %.1fs",
                        func.__name__,
                        attempt,
                        n,
                        exc.__class__.__name__,
                        sleep_for,
                    )
                    await asyncio.sleep(sleep_for)
            # Defensive - mypy can't see that we either return or raise above.
            assert last_exc is not None
            raise last_exc

        return wrapper

    return decorator


# ---------------------------------------------------------------------------
# Screenshot helpers
# ---------------------------------------------------------------------------
def safe_filename(text: str, max_len: int = 80) -> str:
    """Strip characters that are invalid on Windows / macOS / Linux."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("._")
    return (cleaned[:max_len] or "unnamed").lower()


async def take_screenshot(page: Page, label: str) -> Optional[Path]:
    """Save a screenshot of ``page`` to ``screenshots/`` and return its path.

    Never raises - screenshotting must not break the main flow.
    """
    if not CONFIG.take_screenshots_on_error:
        return None
    try:
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        target = SCREENSHOTS_DIR / f"{ts}_{safe_filename(label)}.png"
        await page.screenshot(path=str(target), full_page=True)
        log.info("Saved screenshot: %s", target)
        return target
    except Exception as exc:  # noqa: BLE001 - belt & braces
        log.warning("Could not save screenshot (%s): %s", label, exc)
        return None


@asynccontextmanager
async def screenshot_on_error(page: Page, label: str) -> AsyncIterator[None]:
    """Async context manager that screenshots the page if the block raises.

    Usage::

        async with screenshot_on_error(page, "open-lecture"):
            await page.click(...)
    """
    try:
        yield
    except Exception:
        await take_screenshot(page, f"error_{label}")
        raise


# ---------------------------------------------------------------------------
# Selector resilience
# ---------------------------------------------------------------------------
async def find_first_locator(
    page_or_frame: Any,
    selectors: Iterable[str],
    *,
    timeout_ms: int = 1500,
) -> Optional[Locator]:
    """Return the first locator from ``selectors`` that resolves to >=1 element.

    Why?  Course portals tweak their HTML often and there is rarely a single
    "correct" selector.  We list multiple candidates in ``config.py`` and
    fall through to the first one that matches.

    Parameters
    ----------
    page_or_frame :
        A Playwright ``Page`` or ``Frame`` (both expose ``locator()``).
    selectors :
        Ordered iterable of CSS / Playwright selectors to try.
    timeout_ms :
        Per-selector wait (in ms). Kept short because we may try many.
    """
    for sel in selectors:
        try:
            loc = page_or_frame.locator(sel)
            # ``count()`` is async and returns 0 if nothing matches yet.
            # Wrapping in ``wait_for`` would block on a single selector,
            # so we poll briefly instead.
            deadline = asyncio.get_event_loop().time() + timeout_ms / 1000
            while True:
                if await loc.count() > 0:
                    return loc
                if asyncio.get_event_loop().time() >= deadline:
                    break
                await asyncio.sleep(0.1)
        except PlaywrightError as exc:
            log.debug("Selector %r raised %s", sel, exc)
            continue
    return None


# ---------------------------------------------------------------------------
# DOM debugging
# ---------------------------------------------------------------------------
async def inspect_dom(page: Page, max_depth: int = 4) -> str:
    """Return a compact tree of the visible DOM for debugging.

    Only used when ``CONFIG.verbose_dom_dump`` is enabled.
    """
    js = """
    (maxDepth) => {
        const out = [];
        const walk = (el, depth) => {
            if (depth > maxDepth) return;
            const tag = el.tagName.toLowerCase();
            const id = el.id ? `#${el.id}` : "";
            const cls = el.className && typeof el.className === 'string'
                ? "." + el.className.trim().split(/\\s+/).slice(0,3).join(".")
                : "";
            out.push("  ".repeat(depth) + tag + id + cls);
            for (const child of el.children) walk(child, depth + 1);
        };
        walk(document.body, 0);
        return out.slice(0, 400).join("\\n");
    }
    """
    try:
        return await page.evaluate(js, max_depth)
    except PlaywrightError as exc:
        return f"(could not inspect DOM: {exc})"
