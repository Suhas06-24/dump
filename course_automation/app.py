"""
app
===

Composition root.

The ``Application`` class owns the dependency graph: it constructs and
wires every layer (settings → core → middleware → infrastructure →
workflows) and exposes a single ``run()`` coroutine.

The wiring lives here, in one file, so a developer can answer "where
does X come from?" by reading top-to-bottom.  Every other module
receives its dependencies via constructor injection and never reaches
out for globals - which is what makes them testable in isolation.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

from playwright.async_api import async_playwright

from config.selectors import SelectorRegistry, default_registry
from config.settings import Settings, get_settings
from core.events import (
    Event,
    EventBus,
    LectureCompleted,
    LectureFailed,
    RetryAttempted,
    RetryGivenUp,
    RunFinished,
    RunStarted,
)
from core.protocols import LectureRepository
from infrastructure.browser import BrowserSession
from infrastructure.logging_setup import configure_logging, get_logger
from infrastructure.persistence import (
    JsonLectureRepository,
    RecoveryService,
)
from infrastructure.selector_engine import SelectorEngine
from middleware import (
    CircuitBreaker,
    ExponentialBackoff,
    RetryExecutor,
    RetryPolicy,
)
from workflows import (
    LectureWorkflow,
    LoginWorkflow,
    NavigationWorkflow,
    VideoPlaybackWorkflow,
)

log = get_logger("app")


# ---------------------------------------------------------------------------
# Wiring helper
# ---------------------------------------------------------------------------
@dataclass
class Application:
    """Composition root - build me with ``Application.create()``."""

    settings: Settings
    event_bus: EventBus
    selector_registry: SelectorRegistry
    repository: LectureRepository

    # ------------------------------------------------------------------
    # Factories
    # ------------------------------------------------------------------
    @classmethod
    def create(
        cls,
        *,
        settings: Optional[Settings] = None,
        repository: Optional[LectureRepository] = None,
        selector_registry: Optional[SelectorRegistry] = None,
        event_bus: Optional[EventBus] = None,
    ) -> "Application":
        cfg = settings or get_settings()
        configure_logging(cfg.logging)

        bus = event_bus or EventBus()
        registry = selector_registry or default_registry()
        repo = repository or JsonLectureRepository(
            settings=cfg.persistence,
        )

        # Run startup recovery before any workflow can mutate state.
        RecoveryService(repo, settings=cfg.persistence).run()  # type: ignore[arg-type]

        app = cls(
            settings=cfg,
            event_bus=bus,
            selector_registry=registry,
            repository=repo,
        )
        app._wire_default_subscribers()
        return app

    # ------------------------------------------------------------------
    # Default observers
    # ------------------------------------------------------------------
    def _wire_default_subscribers(self) -> None:
        """Default event subscribers - just structured logging.

        External tools (Slack, Datadog, etc.) hook in by calling
        ``app.event_bus.subscribe(...)`` after ``create()``.
        """

        async def on_event(event: Event) -> None:
            cls = type(event).__name__
            if isinstance(event, LectureCompleted):
                log.info(
                    "[event] %s - %r in %.1fs",
                    cls,
                    event.lecture_title,
                    event.duration_seconds,
                )
            elif isinstance(event, LectureFailed):
                log.error("[event] %s - %r: %s", cls, event.lecture_title, event.error)
            elif isinstance(event, RetryAttempted):
                log.debug(
                    "[event] %s - %s attempt=%d/%d",
                    cls,
                    event.operation,
                    event.attempt,
                    event.max_attempts,
                )
            elif isinstance(event, RetryGivenUp):
                log.error(
                    "[event] %s - %s attempts=%d", cls, event.operation, event.attempts
                )

        self.event_bus.subscribe(Event, on_event)

    # ------------------------------------------------------------------
    # Run
    # ------------------------------------------------------------------
    async def run(self) -> int:
        await self.event_bus.publish(RunStarted())
        started = time.monotonic()
        completed = 0
        failed = 0
        try:
            async with async_playwright() as pw:
                async with BrowserSession(pw, self.settings) as session:
                    selector_engine = SelectorEngine(self.selector_registry)

                    login = LoginWorkflow(session, self.settings, selector_engine)
                    await login.ensure_logged_in()

                    navigation = NavigationWorkflow(
                        session, self.settings, selector_engine
                    )

                    # Per-call retry executors.
                    nav_retry = RetryExecutor(
                        self._navigation_policy(),
                        event_bus=self.event_bus,
                        operation="navigate",
                    )
                    play_retry = RetryExecutor(
                        self._playback_policy(),
                        event_bus=self.event_bus,
                        operation="play",
                    )

                    playback = VideoPlaybackWorkflow(
                        session, self.settings, selector_engine, play_retry
                    )

                    circuit = (
                        CircuitBreaker(
                            name="playback",
                            failure_threshold=self.settings.circuit.failure_threshold,
                            reset_timeout=self.settings.circuit.reset_timeout_seconds,
                            event_bus=self.event_bus,
                            enabled=self.settings.circuit.enabled,
                        )
                        if self.settings.circuit.enabled
                        else None
                    )

                    lecture_workflow = LectureWorkflow(
                        session=session,
                        settings=self.settings,
                        repository=self.repository,
                        navigation=navigation,
                        playback=playback,
                        event_bus=self.event_bus,
                        navigate_retry=nav_retry,
                        circuit=circuit,
                    )

                    modules = await navigation.discover_modules()
                    for module in modules:
                        log.info("=" * 70)
                        log.info("Module: %s", module.title)
                        log.info("=" * 70)
                        await lecture_workflow.process_module(module)

                    completed, failed = self._tally()
        except Exception as exc:  # noqa: BLE001
            log.error("Fatal error: %s", exc, exc_info=True)
            return 1
        finally:
            elapsed = time.monotonic() - started
            log.info("Final progress: %s", self.repository.summary())
            await self.event_bus.publish(
                RunFinished(
                    completed_lectures=completed,
                    failed_lectures=failed,
                    duration_seconds=elapsed,
                )
            )
        return 0

    # ------------------------------------------------------------------
    # Policy builders
    # ------------------------------------------------------------------
    def _navigation_policy(self) -> RetryPolicy:
        r = self.settings.retry
        return RetryPolicy(
            name="navigation",
            max_attempts=r.max_attempts,
            backoff=ExponentialBackoff(
                base=r.base_backoff_seconds,
                factor=2.0,
                max_delay=r.max_backoff_seconds,
                jitter=r.jitter,
            ),
        )

    def _playback_policy(self) -> RetryPolicy:
        r = self.settings.retry
        from core.exceptions import VideoTimeoutError

        return RetryPolicy(
            name="playback",
            max_attempts=r.max_attempts,
            backoff=ExponentialBackoff(
                base=r.base_backoff_seconds,
                factor=2.0,
                max_delay=r.max_backoff_seconds,
                jitter=r.jitter,
            ),
            give_up_on=(VideoTimeoutError,),
        )

    def _tally(self) -> tuple[int, int]:
        completed = 0
        failed = 0
        for module in self.repository.list_modules():
            for lec in module.lectures.values():  # type: ignore[union-attr]
                if lec.status.value == "completed":
                    completed += 1
                elif lec.status.value == "failed":
                    failed += 1
        return completed, failed
