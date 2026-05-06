"""
human_behavior.py
=================

Helpers that make Playwright actions look less like a robot and more
like a tired student watching lectures.

What does "human-like" actually mean here?
------------------------------------------
Bots are detected by behavioural patterns far more than by user agents:

    * clicks landing on the EXACT pixel centre of every button
    * zero delay between actions
    * mouse never moving except to click
    * scrolling that snaps instantly to the bottom
    * perfectly periodic activity (e.g. heartbeats every 30.000 s)

We address each of these with small jitter functions. We do NOT spoof
any browser fingerprint - the goal is to reduce the "uncanny valley"
look of automation, not to circumvent anti-fraud systems.
"""

from __future__ import annotations

import asyncio
import random
from typing import Optional, Tuple

from playwright.async_api import Locator, Page

from config import CONFIG
from logger import get_logger

log = get_logger(__name__)


# ---------------------------------------------------------------------------
# Random delays
# ---------------------------------------------------------------------------
async def short_pause() -> None:
    """A small natural pause between micro-actions (clicks, key presses)."""
    lo, hi = CONFIG.short_delay_range
    await asyncio.sleep(random.uniform(lo, hi))


async def medium_pause() -> None:
    """Pause between lectures."""
    lo, hi = CONFIG.medium_delay_range
    await asyncio.sleep(random.uniform(lo, hi))


async def long_pause() -> None:
    """Pause between modules - simulates a coffee break."""
    lo, hi = CONFIG.long_delay_range
    await asyncio.sleep(random.uniform(lo, hi))


async def jittered_sleep(seconds: float, jitter: float = 0.3) -> None:
    """Sleep ``seconds`` ± ``jitter`` * seconds."""
    delta = seconds * jitter
    await asyncio.sleep(max(0.0, random.uniform(seconds - delta, seconds + delta)))


# ---------------------------------------------------------------------------
# Mouse movement
# ---------------------------------------------------------------------------
async def move_mouse_naturally(
    page: Page,
    target: Tuple[float, float],
    *,
    steps: Optional[int] = None,
) -> None:
    """Move the mouse from its last position to ``target`` along a wobbly path.

    Playwright's ``page.mouse.move(x, y, steps=N)`` already supports
    interpolation. We add per-step jitter so the trajectory isn't a
    perfect straight line.
    """
    n = steps if steps is not None else random.randint(15, 30)
    target_x, target_y = target
    # We don't know the current cursor position (Playwright doesn't expose
    # it cleanly) so we walk through ``n`` waypoints around target.
    for i in range(1, n + 1):
        # Bezier-ish progression - slow start, fast middle, slow end.
        t = i / n
        ease = t * t * (3 - 2 * t)
        x = target_x + random.uniform(-12, 12) * (1 - ease)
        y = target_y + random.uniform(-12, 12) * (1 - ease)
        await page.mouse.move(x, y, steps=1)
        await asyncio.sleep(random.uniform(0.005, 0.025))
    # Settle on the real target.
    await page.mouse.move(target_x, target_y, steps=1)


async def hover_and_click(locator: Locator) -> None:
    """Hover before clicking, with humanised timing.

    Reasons:
        * many sites attach event handlers on ``mouseenter`` that need to
          fire before the click is meaningful (e.g. revealing a button);
        * landing on the exact centre of an element every time is one of
          the easiest ways to get flagged as a bot.
    """
    await locator.scroll_into_view_if_needed()
    box = await locator.bounding_box()
    if box is None:
        # Element has zero size or is detached - fall back to plain click.
        await locator.click()
        return
    # Pick a random offset inside the element, weighted toward the centre.
    cx = box["x"] + box["width"] / 2 + random.uniform(-box["width"] * 0.2, box["width"] * 0.2)
    cy = box["y"] + box["height"] / 2 + random.uniform(-box["height"] * 0.2, box["height"] * 0.2)

    page = locator.page
    await move_mouse_naturally(page, (cx, cy))
    await page.mouse.down()
    await jittered_sleep(0.06, jitter=0.5)
    await page.mouse.up()
    await short_pause()


# ---------------------------------------------------------------------------
# Scrolling
# ---------------------------------------------------------------------------
async def random_scroll(page: Page, *, max_steps: int = 4) -> None:
    """Scroll the page by a random amount in a few steps.

    Used between actions so the viewport position changes gradually
    rather than teleporting to specific elements.
    """
    steps = random.randint(1, max_steps)
    for _ in range(steps):
        delta = random.choice([-1, 1]) * random.randint(120, 480)
        await page.mouse.wheel(0, delta)
        await jittered_sleep(0.4, jitter=0.5)


# ---------------------------------------------------------------------------
# Keep-alive watchdog
# ---------------------------------------------------------------------------
async def keep_alive(page: Page, stop_event: asyncio.Event) -> None:
    """Background coroutine that nudges the mouse / keys while the video
    plays, defeating naive idle-detection.

    Runs until ``stop_event`` is set by the caller (typically when the
    video reports ``ended``).

    Why a coroutine and not a thread?
        Playwright's API is async-only and isn't safe to call from
        multiple threads. ``asyncio.create_task`` runs this concurrently
        on the same event loop as the main automation.
    """
    log.debug("Keep-alive watchdog started")
    try:
        while not stop_event.is_set():
            try:
                # Tiny mouse wiggle near the centre of the viewport.
                vw = CONFIG.viewport_width
                vh = CONFIG.viewport_height
                x = vw / 2 + random.uniform(-100, 100)
                y = vh / 2 + random.uniform(-100, 100)
                await page.mouse.move(x, y, steps=random.randint(3, 8))

                # Occasionally press a harmless key (Shift) to keep the
                # tab "active" without affecting the player.
                if random.random() < 0.25:
                    await page.keyboard.press("Shift")
            except Exception as exc:  # noqa: BLE001
                log.debug("Keep-alive nudge skipped: %s", exc)

            # ``asyncio.wait_for`` lets us interrupt the sleep when the
            # stop event is set, instead of waiting the full interval.
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=CONFIG.keepalive_interval_seconds,
                )
            except asyncio.TimeoutError:
                continue
    finally:
        log.debug("Keep-alive watchdog stopped")
