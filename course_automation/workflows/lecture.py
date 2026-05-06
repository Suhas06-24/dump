"""
workflows.lecture
=================

The per-lecture pipeline.  This is where retry, circuit breaking,
event publishing and persistence all converge for a single lecture.

Each ``LectureWorkflow.process(module, lecture)`` call goes through:

    1. Skip if already terminal in the repository.
    2. Mark IN_PROGRESS + persist.
    3. Navigate to lecture URL (under retry).
    4. Play video to completion (under retry + circuit breaker).
    5. Click "Mark complete" (best effort).
    6. Mark COMPLETED + persist.

Failures along the way roll the lecture back to FAILED with the
exception captured in ``last_error``; the run continues.
"""

from __future__ import annotations

import time
from typing import Optional

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from config.settings import Settings
from core.domain import Lecture, LectureStatus, Module
from core.events import (
    EventBus,
    LectureCompleted,
    LectureFailed,
    LectureSkipped,
    LectureStarted,
    ModuleFinished,
    ModuleStarted,
)
from core.exceptions import CircuitOpenError
from core.protocols import LectureRepository
from humanization.delays import long_pause, medium_pause
from humanization.pointer import random_scroll
from infrastructure.browser import BrowserSession
from infrastructure.logging_setup import get_logger
from middleware import (
    CircuitBreaker,
    RetryExecutor,
    screenshot_on_error,
    timed,
)
from workflows.navigation import NavigationWorkflow
from workflows.playback import VideoPlaybackWorkflow

log = get_logger("workflows.lecture")


class LectureWorkflow:
    def __init__(
        self,
        session: BrowserSession,
        settings: Settings,
        repository: LectureRepository,
        navigation: NavigationWorkflow,
        playback: VideoPlaybackWorkflow,
        event_bus: EventBus,
        navigate_retry: RetryExecutor,
        circuit: Optional[CircuitBreaker] = None,
    ) -> None:
        self._session = session
        self._settings = settings
        self._repo = repository
        self._navigation = navigation
        self._playback = playback
        self._bus = event_bus
        self._nav_retry = navigate_retry
        self._circuit = circuit

    # ==================================================================
    # Module-level orchestration
    # ==================================================================
    async def process_module(self, module: Module) -> None:
        await self._bus.publish(
            ModuleStarted(module_id=module.id, module_title=module.title)
        )
        # 1. Persist module + freshly-discovered lectures.
        self._repo.upsert_module(module.id, module.title, module.url)
        try:
            lectures = await self._navigation.discover_lectures(module)
        except Exception as exc:  # noqa: BLE001
            log.error("Lecture discovery failed for %r: %s", module.title, exc)
            await self._session.screenshot(f"discovery_failed_{module.id}")
            await self._bus.publish(
                ModuleFinished(
                    module_id=module.id,
                    module_title=module.title,
                    completed=0,
                    failed=0,
                )
            )
            return

        for lec in lectures:
            self._repo.upsert_lecture(module.id, lec.id, lec.title, lec.url)
            if lec.status == LectureStatus.COMPLETED:
                # Persist the discovered "already complete" status.
                stored = self._repo.get_module(module.id).lectures[lec.id]  # type: ignore[union-attr]
                if stored.status != LectureStatus.COMPLETED:
                    stored.mark_completed()
                    self._repo.update_lecture(module.id, stored)

        # 2. Process each lecture sequentially.
        completed = 0
        failed = 0
        for i, lec in enumerate(lectures):
            stored = self._repo.get_module(module.id).lectures[lec.id]  # type: ignore[union-attr]
            ok = await self.process_lecture(module, stored)
            if ok:
                completed += 1
            else:
                failed += 1
                # Failed lectures: re-anchor on the module page so
                # subsequent navigation isn't sitting on a broken view.
                try:
                    await self._session.page.goto(
                        module.url, wait_until="domcontentloaded"
                    )
                except PlaywrightTimeoutError:
                    pass

            if ok and i < len(lectures) - 1:
                used_next = await self._playback.click_next_lecture(log)
                if not used_next:
                    try:
                        await self._session.page.goto(
                            module.url, wait_until="domcontentloaded"
                        )
                    except PlaywrightTimeoutError:
                        pass
            await medium_pause(self._settings.human)

        await self._bus.publish(
            ModuleFinished(
                module_id=module.id,
                module_title=module.title,
                completed=completed,
                failed=failed,
            )
        )
        await long_pause(self._settings.human)

    # ==================================================================
    # Per-lecture pipeline
    # ==================================================================
    async def process_lecture(self, module: Module, lecture: Lecture) -> bool:
        ctx_log = log.bind(
            module_name=module.title,
            lecture_name=lecture.title,
            operation=f"lec[{lecture.id}]",
        )

        if self._repo.is_completed(module.id, lecture.id):
            ctx_log.info("Skipping - already completed")
            await self._bus.publish(
                LectureSkipped(
                    module_id=module.id,
                    lecture_id=lecture.id,
                    reason="already_completed",
                )
            )
            return True

        # Mark IN_PROGRESS in the repo so a crash here can be cleaned up
        # by the RecoveryService on the next run.
        lecture.mark_in_progress()
        self._repo.update_lecture(module.id, lecture)

        await self._bus.publish(
            LectureStarted(
                module_id=module.id,
                lecture_id=lecture.id,
                lecture_title=lecture.title,
                attempt=lecture.attempts,
            )
        )

        start = time.monotonic()
        try:
            async with screenshot_on_error(self._session, f"lecture_{lecture.id}"):
                async with timed(f"lecture[{lecture.title}]"):
                    await self._navigate_to_lecture(lecture, ctx_log)
                    duration = await self._play_with_circuit(ctx_log)
                    await self._playback.click_mark_complete(ctx_log)
        except CircuitOpenError as exc:
            ctx_log.error("Circuit breaker rejected the call: %s", exc)
            return self._fail(module, lecture, exc, ctx_log)
        except Exception as exc:  # noqa: BLE001
            ctx_log.error("Lecture failed: %s", exc, exc_info=True)
            return self._fail(module, lecture, exc, ctx_log)

        wallclock = time.monotonic() - start
        lecture.duration_seconds = duration
        lecture.mark_completed()
        self._repo.update_lecture(module.id, lecture)

        await self._bus.publish(
            LectureCompleted(
                module_id=module.id,
                lecture_id=lecture.id,
                lecture_title=lecture.title,
                duration_seconds=wallclock,
            )
        )
        ctx_log.info("Lecture completed successfully in %.1fs", wallclock)
        return True

    # ------------------------------------------------------------------
    # Pipeline stages
    # ------------------------------------------------------------------
    async def _navigate_to_lecture(self, lecture: Lecture, ctx_log) -> None:
        async def go() -> None:
            ctx_log.info("Opening lecture: %s", lecture.url)
            await self._session.page.goto(lecture.url, wait_until="domcontentloaded")
            await medium_pause(self._settings.human)
            await random_scroll(self._session.page, max_steps=2)

        await self._nav_retry.run(go)

    async def _play_with_circuit(self, ctx_log) -> float:
        """Run playback through the circuit breaker (if configured)."""

        async def play() -> float:
            return await self._playback.play_to_completion(log_ctx=ctx_log)

        if self._circuit is None:
            return await play()
        return await self._circuit.call(play)

    # ------------------------------------------------------------------
    def _fail(self, module: Module, lecture: Lecture, exc: BaseException, ctx_log) -> bool:
        lecture.mark_failed(f"{type(exc).__name__}: {exc}")
        self._repo.update_lecture(module.id, lecture)
        # ``self._bus.publish`` is async; we publish synchronously by
        # scheduling it.  The orchestrator's loop will pick it up.
        self._bus.publish_nowait(
            LectureFailed(
                module_id=module.id,
                lecture_id=lecture.id,
                lecture_title=lecture.title,
                error=str(exc),
            )
        )
        ctx_log.warning("Continuing past failed lecture")
        return False
