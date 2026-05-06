"""
workflows.playback
==================

HTML5 ``<video>`` control: locate, play, watch until ``ended``, mark
complete, click "Next".

Compared with the old flat ``video_handler.py``
-----------------------------------------------
* Selectors come through the engine (``VIDEO_PLAYER``,
  ``MARK_COMPLETE_BUTTON``, ``NEXT_LECTURE_BUTTON``).
* Retries are driven by an injected ``RetryExecutor`` so the policy is
  visible in the constructor instead of buried in a decorator.
* The "wait for end" loop is broken into clearly named helpers:
  ``_poll_state``, ``_handle_pause``, ``_handle_stall``,
  ``_log_progress``.
* Hard ceilings raise typed exceptions
  (``VideoTimeoutError``, ``VideoStalledError``,
  ``VideoNotFoundError``) so middleware can react accordingly.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Optional, Tuple

from playwright.async_api import ElementHandle, Frame

from config.selectors import SelectorIntent
from config.settings import Settings
from core.exceptions import (
    VideoNotFoundError,
    VideoStalledError,
    VideoTimeoutError,
)
from core.protocols import SelectorEngineProtocol
from humanization.delays import medium_pause, short_pause
from humanization.keepalive import KeepAliveWatchdog
from humanization.pointer import hover_and_click
from infrastructure.browser import BrowserSession
from infrastructure.logging_setup import ContextLogger, get_logger
from middleware import RetryExecutor

_default_log = get_logger("workflows.playback")


class VideoPlaybackWorkflow:
    def __init__(
        self,
        session: BrowserSession,
        settings: Settings,
        selectors: SelectorEngineProtocol,
        retry_executor: RetryExecutor,
    ) -> None:
        self._session = session
        self._settings = settings
        self._selectors = selectors
        self._retry = retry_executor

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------
    async def play_to_completion(
        self, *, log_ctx: Optional[ContextLogger] = None
    ) -> float:
        """Play the video on the current page through to ``ended``.

        Returns the elapsed playback wall-clock seconds.
        """
        log_ctx = log_ctx or _default_log
        return await self._retry.run(self._play_once, log_ctx)

    async def click_mark_complete(self, log_ctx: ContextLogger) -> bool:
        loc = await self._selectors.resolve(
            self._session.page,
            SelectorIntent.MARK_COMPLETE_BUTTON,
            timeout_ms=2000,
        )
        if loc is None:
            log_ctx.debug("No 'Mark complete' button found - assuming auto-marking")
            return False
        try:
            await hover_and_click(loc.first)
            log_ctx.info("Clicked 'Mark as complete'")
            await medium_pause(self._settings.human)
            return True
        except Exception as exc:  # noqa: BLE001
            log_ctx.warning("Could not click 'Mark complete': %s", exc)
            await self._session.screenshot("mark_complete_failed")
            return False

    async def click_next_lecture(self, log_ctx: ContextLogger) -> bool:
        loc = await self._selectors.resolve(
            self._session.page,
            SelectorIntent.NEXT_LECTURE_BUTTON,
            timeout_ms=2000,
        )
        if loc is None:
            return False
        try:
            await hover_and_click(loc.first)
            log_ctx.info("Clicked 'Next lecture'")
            try:
                await self._session.page.wait_for_load_state(
                    "domcontentloaded", timeout=15_000
                )
            except Exception:  # noqa: BLE001
                pass
            await medium_pause(self._settings.human)
            return True
        except Exception as exc:  # noqa: BLE001
            log_ctx.warning("Could not click 'Next': %s", exc)
            return False

    # ------------------------------------------------------------------
    # Internal: a single playback attempt
    # ------------------------------------------------------------------
    async def _play_once(self, log_ctx: ContextLogger) -> float:
        frame, handle = await self._find_video()
        log_ctx.info("Located <video> in frame: %s", frame.url or "(top)")

        await self._start_playback(frame, handle, log_ctx)

        watchdog = KeepAliveWatchdog(self._session.page, self._settings.human)
        start = time.monotonic()
        async with watchdog.running():
            await self._wait_until_ended(handle, log_ctx)
        return time.monotonic() - start

    # ------------------------------------------------------------------
    # Locating the <video>
    # ------------------------------------------------------------------
    async def _find_video(self) -> Tuple[Frame, ElementHandle]:
        deadline = (
            asyncio.get_event_loop().time()
            + self._settings.browser.default_timeout_ms / 1000
        )
        last_error: Optional[BaseException] = None
        while asyncio.get_event_loop().time() < deadline:
            for frame in self._session.all_frames():
                try:
                    handle = await frame.query_selector("video")
                except Exception as exc:  # noqa: BLE001
                    last_error = exc
                    continue
                if handle is None:
                    continue
                try:
                    ready = await handle.evaluate("v => v.readyState >= 1")
                except Exception as exc:  # noqa: BLE001
                    last_error = exc
                    continue
                if ready:
                    return frame, handle
            await asyncio.sleep(0.5)
        raise VideoNotFoundError(
            "No <video> element found on the page or any iframe",
            context={"last_error": str(last_error) if last_error else None},
        )

    # ------------------------------------------------------------------
    # Starting playback
    # ------------------------------------------------------------------
    async def _start_playback(
        self,
        frame: Frame,
        handle: ElementHandle,
        log_ctx: ContextLogger,
    ) -> None:
        if self._settings.playback.mute:
            await handle.evaluate("v => { v.muted = true; }")

        # First, simulate a real user click on the player area.
        try:
            box = await handle.bounding_box()
            if box:
                page = frame.page
                cx = box["x"] + box["width"] / 2
                cy = box["y"] + box["height"] / 2
                await page.mouse.move(cx, cy, steps=10)
                await page.mouse.click(cx, cy, delay=80)
                await short_pause(self._settings.human)
        except Exception as exc:  # noqa: BLE001
            log_ctx.debug("Player click failed (%s) - falling back to JS play()", exc)

        result: dict = await handle.evaluate(
            """
            async v => {
                try { await v.play(); return { ok: true }; }
                catch (e) { return { ok: false, error: String(e) }; }
            }
            """
        )
        if not result.get("ok"):
            log_ctx.warning("video.play() rejected: %s", result.get("error"))
            try:
                await frame.evaluate("document.body.click()")
            except Exception:  # noqa: BLE001
                pass
            await short_pause(self._settings.human)
            await handle.evaluate("v => v.play().catch(() => {})")

        await handle.evaluate(
            "(v, rate) => { v.playbackRate = rate; }",
            self._settings.playback.rate,
        )
        log_ctx.info(
            "Playback started at %.2fx (muted=%s)",
            self._settings.playback.rate,
            self._settings.playback.mute,
        )

    # ------------------------------------------------------------------
    # Waiting for completion
    # ------------------------------------------------------------------
    async def _wait_until_ended(
        self, handle: ElementHandle, log_ctx: ContextLogger
    ) -> None:
        cfg = self._settings.playback
        loop = asyncio.get_event_loop()
        start = loop.time()
        last_log = 0.0
        last_progress_time = start
        last_current_time = -1.0
        stall_strikes = 0

        while True:
            if loop.time() - start > cfg.video_max_seconds:
                raise VideoTimeoutError(
                    f"Video did not finish within {cfg.video_max_seconds}s"
                )

            state = await self._poll_state(handle, log_ctx)
            if state is None:
                await asyncio.sleep(2)
                continue

            if self._is_finished(state):
                log_ctx.info(
                    "Reached end of video (%.1fs / %.1fs)",
                    state["currentTime"],
                    state["duration"] or -1,
                )
                return

            await self._handle_pause(handle, state, log_ctx)

            now = loop.time()
            if state["currentTime"] > last_current_time + 0.1:
                last_current_time = state["currentTime"]
                last_progress_time = now
                stall_strikes = 0
            elif now - last_progress_time > cfg.stall_window_seconds:
                stall_strikes += 1
                await self._handle_stall(handle, state, stall_strikes, log_ctx)
                last_progress_time = now
                if stall_strikes >= cfg.stall_strikes_allowed:
                    raise VideoStalledError(
                        "Video stalled - giving up after repeated strikes",
                        context={
                            "strikes": stall_strikes,
                            "currentTime": state["currentTime"],
                        },
                    )

            if now - last_log > cfg.progress_log_interval_seconds:
                last_log = now
                self._log_progress(state, log_ctx)

            await asyncio.sleep(cfg.poll_interval_seconds)

            if abs(state.get("playbackRate", 1.0) - cfg.rate) > 0.05:
                await handle.evaluate(
                    "(v, r) => { v.playbackRate = r; }", cfg.rate
                )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    async def _poll_state(
        self,
        handle: ElementHandle,
        log_ctx: ContextLogger,
    ) -> Optional[dict[str, Any]]:
        try:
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
                    buffered: v.buffered.length ? v.buffered.end(v.buffered.length - 1) : 0
                })
                """
            )
        except Exception as exc:  # noqa: BLE001
            log_ctx.warning("Could not read video state (%s); retrying", exc)
            return None

    @staticmethod
    def _is_finished(state: dict) -> bool:
        if state["ended"]:
            return True
        duration = state["duration"]
        return (
            duration is not None
            and duration > 0
            and state["currentTime"] >= duration - 0.75
        )

    async def _handle_pause(
        self,
        handle: ElementHandle,
        state: dict,
        log_ctx: ContextLogger,
    ) -> None:
        if state["paused"] and not state["ended"]:
            log_ctx.debug("Video paused unexpectedly - resuming")
            await handle.evaluate("v => v.play().catch(() => {})")

    async def _handle_stall(
        self,
        handle: ElementHandle,
        state: dict,
        strike: int,
        log_ctx: ContextLogger,
    ) -> None:
        log_ctx.warning(
            "Playback stalled at %.1fs (strike %d/%d)",
            state["currentTime"],
            strike,
            self._settings.playback.stall_strikes_allowed,
        )
        await handle.evaluate(
            """
            v => {
                try {
                    v.currentTime = v.currentTime;
                    v.play().catch(() => {});
                } catch (e) {}
            }
            """
        )

    def _log_progress(self, state: dict, log_ctx: ContextLogger) -> None:
        duration = state["duration"]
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
