"""
humanization.pointer
====================

Functions that move the mouse / scroll the page in a way that looks
less like automation:

* ``move_mouse_naturally``  - wobbly Bezier-ish path to a target pixel,
* ``hover_and_click``       - scroll-into-view + jittered click offset,
* ``random_scroll``         - irregular wheel scrolling.

We do **not** spoof browser fingerprints; the goal is to defeat naive
behavioural detection, not adversarial anti-bot systems.
"""

from __future__ import annotations

import asyncio
import random
from typing import Optional, Tuple

from playwright.async_api import Locator, Page

from humanization.delays import jittered_sleep, short_pause


async def move_mouse_naturally(
    page: Page,
    target: Tuple[float, float],
    *,
    steps: Optional[int] = None,
    jitter_pixels: float = 12.0,
) -> None:
    """Walk the mouse to ``target`` along a wobbly curve."""
    n = steps if steps is not None else random.randint(15, 30)
    target_x, target_y = target
    for i in range(1, n + 1):
        t = i / n
        # Smoothstep easing - slow start / slow end.
        ease = t * t * (3 - 2 * t)
        x = target_x + random.uniform(-jitter_pixels, jitter_pixels) * (1 - ease)
        y = target_y + random.uniform(-jitter_pixels, jitter_pixels) * (1 - ease)
        await page.mouse.move(x, y, steps=1)
        await asyncio.sleep(random.uniform(0.005, 0.025))
    await page.mouse.move(target_x, target_y, steps=1)


async def hover_and_click(locator: Locator, *, jitter_pixels: float = 12.0) -> None:
    """Hover near (not exactly on) the centre of ``locator`` then click.

    Why bother?
        * Many SPAs reveal handlers on ``mouseenter``; firing the click
          before a hover would miss them.
        * A bot that always lands on the precise pixel centre of every
          element is one of the easiest signals to fingerprint.
    """
    await locator.scroll_into_view_if_needed()
    box = await locator.bounding_box()
    if box is None:
        await locator.click()
        return

    cx = box["x"] + box["width"] / 2 + random.uniform(-box["width"] * 0.2, box["width"] * 0.2)
    cy = box["y"] + box["height"] / 2 + random.uniform(-box["height"] * 0.2, box["height"] * 0.2)
    page = locator.page

    await move_mouse_naturally(page, (cx, cy), jitter_pixels=jitter_pixels)
    await page.mouse.down()
    await jittered_sleep(0.06, jitter=0.5)
    await page.mouse.up()
    await short_pause()


async def random_scroll(page: Page, *, max_steps: int = 4) -> None:
    """Scroll the viewport irregularly in a few mouse-wheel ticks."""
    steps = random.randint(1, max_steps)
    for _ in range(steps):
        delta = random.choice([-1, 1]) * random.randint(120, 480)
        await page.mouse.wheel(0, delta)
        await jittered_sleep(0.4, jitter=0.5)
