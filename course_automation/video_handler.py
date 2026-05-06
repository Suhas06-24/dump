"""
video_handler.py
================

Everything related to controlling the HTML5 ``<video>`` element on a
lecture page.

What this module does
---------------------
1. Find the right ``<video>`` element, even when it's inside an iframe.
2. Click play (using a real DOM click, not a JS hack).
3. Set the playback rate.
4. Wait for the video to actually finish, with these guards:
       * a hard timeout (``CONFIG.video_max_seconds``);
       * tolerance for buffering / pauses;
       * a keep-alive watchdog jiggling the mouse;
       * regular progress logging.
5. Click "Mark as complete" / "Next" if the portal exposes them.

Beginner notes - iframes
------------------------
A web page can embed another page inside an ``<iframe>``. From the
parent page's perspective, the iframe's DOM is sandboxed. Playwright
exposes each frame separately - ``page.frames`` returns all of them,
and you call ``.locator(...)`` / ``.evaluate(...)`` on a specific frame
to interact with its contents. We iterate over all frames looking for
a ``<video>`` element.
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from playwright.async_api import (
    ElementHandle,
    Frame,
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
)

from config import CONFIG
from human_behavior import (
    hover_and_click,
    keep_alive,
    medium_pause,
    short_pause,
)
from logger import ContextLogger, get_logger
from utils import (
    async_retry,
    find_first_locator,
    screenshot_on_error,
    take_screenshot,
)

log = get_logger(__name__)


# ---------------------------------------------------------------------------
# Locating the video element
# ---------------------------------------------------------------------------
async def _find_video_in_frame(frame: Frame) -> Optional[ElementHandle]:
    """Return an ``ElementHandle`` to the first ``<video>`` in ``frame``.

    Why ``ElementHandle`` and not ``Locator``?
        Locators are lazy - they re-run their query every action.  For
        the video element we want a handle to a specific live element so
        we can poll its ``currentTime`` repeatedly without re-querying.
    """
    try:
        return await frame.query_selector("video")
    except Exception:  # noqa: BLE001
        return None


async def find_video(page: Page) -> tuple[Frame, ElementHandle]:
    """Search the page (and every iframe) for a ``<video>`` element.

    Raises ``RuntimeError`` if nothing matched after a few seconds.
    """
    deadline = asyncio.get_event_loop().time() + CONFIG.default_timeout_ms / 1000
    while asyncio.get_event_loop().time() < deadline:
        for frame in page.frames:
            handle = await _find_video_in_frame(frame)
            if handle is not None:
                # Make sure the video has metadata (otherwise duration is NaN).
                ready = await handle.evaluate("v => v.readyState >= 1")
                if ready:
                    return frame, handle
        await asyncio.sleep(0.5)
    raise RuntimeError("No <video> element found on the page or any iframe")


# ---------------------------------------------------------------------------
# Playback control
# ---------------------------------------------------------------------------
async def _video_state(handle: ElementHandle) -> dict[str, Any]:
    """Poll the video's key properties in a single round-trip.

    Bundling everything into one ``evaluate`` call is much faster than
    issuing one round-trip per property.
    """
    return await handle.evaluate(
        """
        v => ({
            paused: v.paused,
            ended: v.ended,
            duration: Number.isFinite(v.duration) ? v.duration : null,
            currentTime: v.currentTime,
            readyState: v.readyState,
            playbackRate: v.playbackRate,
            networkState: v.networkState,
            buffered: v.buffered.length ? v.buffered.end(v.buffered.length - 1) : 0,
            muted: v.muted,
            src: v.currentSrc || v.src
        })
        """
    )


async def _start_playback(
    page: Page,
    frame: Frame,
    handle: ElementHandle,
    log_ctx: ContextLogger,
) -> None:
    """Click play and apply playback options.

    We try a real click first (via the human_behavior helpers).
    If that fails - some custom players intercept clicks - we fall back
    to ``video.play()``.
    """
    if CONFIG.mute_video:
        await handle.evaluate("v => { v.muted = true; }")

    # Try to click the player area to engage focus, then issue play().
    try:
        bbox = await handle.bounding_box()
        if bbox:
            page = frame.page
            cx = bbox["x"] + bbox["width"] / 2
            cy = bbox["y"] + bbox["height"] / 2
            await page.mouse.move(cx, cy, steps=10)
            await page.mouse.click(cx, cy, delay=80)
            await short_pause()
    except Exception as exc:  # noqa: BLE001
        log_ctx.debug("Player click failed (%s) - falling back to JS play()", exc)

    # Always issue a programmatic ``play()`` as a backup. ``play()``
    # returns a promise so we await it - this surfaces autoplay errors.
    play_result: dict[str, Any] = await handle.evaluate(
        """
        async v => {
            try {
                await v.play();
                return { ok: true };
            } catch (e) {
                return { ok: false, error: String(e) };
            }
        }
        """
    )
    if not play_result.get("ok"):
        log_ctx.warning("video.play() rejected: %s", play_result.get("error"))
        # Some browsers block autoplay until a user gesture. Do a
        # synthetic click on the body and try again.
        await frame.evaluate("document.body.click()")
        await short_pause()
        await handle.evaluate("v => v.play().catch(() => {})")

    # Apply playback rate AFTER playback starts; some players reset it.
    await handle.evaluate(
        "(v, rate) => { v.playbackRate = rate; }",
        CONFIG.playback_rate,
    )
    log_ctx.info(
        "Playback started at %.2fx (muted=%s)",
        CONFIG.playback_rate,
        CONFIG.mute_video,
    )


# ---------------------------------------------------------------------------
# Waiting for completion
# ---------------------------------------------------------------------------
async def _wait_until_ended(
    page: Page,
    handle: ElementHandle,
    log_ctx: ContextLogger,
) -> None:
    """Poll the video until ``ended`` is true (or we hit a hard ceiling).

    We're deliberately *not* using ``video.addEventListener('ended', ...)``
    via Playwright because the event can fire while we're between polls
    and we'd never see it. Polling ``v.ended`` and ``currentTime``
    against ``duration`` is more reliable.
    """
    start_loop = asyncio.get_event_loop().time()
    last_log = 0.0
    last_progress_time = start_loop
    last_current_time = -1.0
    stall_strikes = 0
    last_state: dict[str, Any] = {}

    while True:
        elapsed = asyncio.get_event_loop().time() - start_loop
        if elapsed > CONFIG.video_max_seconds:
            raise TimeoutError(
                f"Video did not finish within {CONFIG.video_max_seconds}s"
            )

        try:
            state = await _video_state(handle)
        except Exception as exc:  # noqa: BLE001
            log_ctx.warning("Could not read video state (%s); retrying", exc)
            await asyncio.sleep(2)
            continue
        last_state = state

        # Done?
        if state["ended"]:
            log_ctx.info("Video reported ended=true")
            return
        duration = state["duration"]
        if (
            duration is not None
            and duration > 0
            and state["currentTime"] >= duration - 0.75
        ):
            log_ctx.info(
                "Reached end of video (%.1fs / %.1fs)",
                state["currentTime"],
                duration,
            )
            return

        # Recover from accidental pauses (e.g. user clicked, ad overlay).
        if state["paused"] and not state["ended"]:
            log_ctx.debug("Video paused unexpectedly - resuming")
            await handle.evaluate("v => v.play().catch(() => {})")

        # Detect stalls. ``currentTime`` should be monotonically
        # increasing (allowing for buffering hiccups).
        now = asyncio.get_event_loop().time()
        if state["currentTime"] > last_current_time + 0.1:
            last_current_time = state["currentTime"]
            last_progress_time = now
            stall_strikes = 0
        elif now - last_progress_time > 20:
            stall_strikes += 1
            log_ctx.warning(
                "Playback stalled at %.1fs (strike %d/3)",
                state["currentTime"],
                stall_strikes,
            )
            await handle.evaluate(
                """
                v => {
                    try {
                        v.currentTime = v.currentTime;  // nudge buffer
                        v.play().catch(() => {});
                    } catch (e) {}
                }
                """
            )
            last_progress_time = now
            if stall_strikes >= 3:
                raise RuntimeError("Video stalled - giving up after 3 strikes")

        # Periodic progress log (every ~30s wallclock).
        if now - last_log > 30:
            last_log = now
            if duration:
                pct = 100 * state["currentTime"] / duration
                log_ctx.info(
                    "Progress %.1f%% (%.0fs / %.0fs, rate=%.2fx)",
                    pct,
                    state["currentTime"],
                    duration,
                    state["playbackRate"],
                )
            else:
                log_ctx.info(
                    "Progress %.0fs (duration unknown, rate=%.2fx)",
                    state["currentTime"],
                    state["playbackRate"],
                )

        await asyncio.sleep(2.0)

        # Re-assert playback rate periodically (some players reset it
        # after buffering events).
        if abs(last_state.get("playbackRate", 1.0) - CONFIG.playback_rate) > 0.05:
            await handle.evaluate(
                "(v, r) => { v.playbackRate = r; }", CONFIG.playback_rate
            )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
@async_retry()
async def play_video_on_page(
    page: Page,
    *,
    log_ctx: Optional[ContextLogger] = None,
) -> None:
    """Find, play and wait-out the video on the currently-loaded page.

    Wraps the whole flow in retry + screenshot-on-error.
    """
    log_ctx = log_ctx or log
    async with screenshot_on_error(page, "video"):
        frame, handle = await find_video(page)
        log_ctx.info("Located <video> in frame: %s", frame.url or "(top)")

        await _start_playback(page, frame, handle, log_ctx)

        # Spin up the keep-alive watchdog as a separate task. It runs
        # concurrently with our wait loop; we cancel it as soon as the
        # video ends (or we error out).
        stop_event = asyncio.Event()
        watchdog = asyncio.create_task(keep_alive(page, stop_event))
        try:
            await _wait_until_ended(page, handle, log_ctx)
        finally:
            stop_event.set()
            try:
                await asyncio.wait_for(watchdog, timeout=5)
            except asyncio.TimeoutError:
                watchdog.cancel()


# ---------------------------------------------------------------------------
# Post-video UI: "Mark complete" + "Next"
# ---------------------------------------------------------------------------
async def click_mark_complete(page: Page, log_ctx: ContextLogger) -> bool:
    """Click "Mark as complete" if the button is present.

    Returns True iff a click happened. Many portals auto-mark on full
    playback, in which case we just skip this step.
    """
    loc = await find_first_locator(
        page, CONFIG.mark_complete_button_selectors, timeout_ms=2000
    )
    if loc is None:
        log_ctx.debug("No 'Mark complete' button found - assuming auto-marking")
        return False
    try:
        await hover_and_click(loc.first)
        log_ctx.info("Clicked 'Mark as complete'")
        await medium_pause()
        return True
    except Exception as exc:  # noqa: BLE001
        log_ctx.warning("Could not click 'Mark complete': %s", exc)
        await take_screenshot(page, "mark_complete_failed")
        return False


async def click_next_lecture(page: Page, log_ctx: ContextLogger) -> bool:
    """Click the 'Next lecture' button if present.

    Returns True iff a click happened. The navigator will fall back to
    re-traversing the module list when this returns False.
    """
    loc = await find_first_locator(
        page, CONFIG.next_lecture_button_selectors, timeout_ms=2000
    )
    if loc is None:
        return False
    try:
        await hover_and_click(loc.first)
        log_ctx.info("Clicked 'Next lecture'")
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=15000)
        except PlaywrightTimeoutError:
            pass
        await medium_pause()
        return True
    except Exception as exc:  # noqa: BLE001
        log_ctx.warning("Could not click 'Next': %s", exc)
        return False


__all__ = [
    "find_video",
    "play_video_on_page",
    "click_mark_complete",
    "click_next_lecture",
]
