"""
core.events
===========

Lightweight async event bus + a catalogue of domain events.

Why an event bus?
-----------------
The orchestrator already logs things, but logging mixes "control flow"
concerns (decide what to do next) with "observation" concerns (record
what happened).  A bus gives us:

* clean instrumentation: telemetry / metrics / Slack notifications
  subscribe to events without touching workflow code,
* trivial test isolation: tests can subscribe to ``LectureCompleted``
  to assert behaviour without intercepting log output,
* extensibility: new dashboards or notifiers are just new subscribers.

Design notes
------------
* Events are plain ``@dataclass(frozen=True)`` value objects - no
  inheritance gymnastics, no metaclasses.
* Subscribers can be sync OR async; the bus awaits async ones and runs
  sync ones in-line.  Errors in subscribers never propagate back to
  the publisher (that would be a violation of responsibility).
* The bus is fire-and-forget; it doesn't queue or persist.  If you need
  durable events, write a subscriber that pushes to your queue.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, DefaultDict, List, Type, TypeVar, Union
from collections import defaultdict


# ---------------------------------------------------------------------------
# Event base + concrete events
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Event:
    """Marker base class. Concrete events should be ``frozen=True``."""

    timestamp: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc),
        compare=False,
    )


@dataclass(frozen=True)
class RunStarted(Event):
    pass


@dataclass(frozen=True)
class RunFinished(Event):
    completed_lectures: int = 0
    failed_lectures: int = 0
    duration_seconds: float = 0.0


@dataclass(frozen=True)
class ModuleStarted(Event):
    module_id: str = ""
    module_title: str = ""


@dataclass(frozen=True)
class ModuleFinished(Event):
    module_id: str = ""
    module_title: str = ""
    completed: int = 0
    failed: int = 0


@dataclass(frozen=True)
class LectureStarted(Event):
    module_id: str = ""
    lecture_id: str = ""
    lecture_title: str = ""
    attempt: int = 1


@dataclass(frozen=True)
class LectureCompleted(Event):
    module_id: str = ""
    lecture_id: str = ""
    lecture_title: str = ""
    duration_seconds: float = 0.0


@dataclass(frozen=True)
class LectureFailed(Event):
    module_id: str = ""
    lecture_id: str = ""
    lecture_title: str = ""
    error: str = ""


@dataclass(frozen=True)
class LectureSkipped(Event):
    module_id: str = ""
    lecture_id: str = ""
    reason: str = ""


@dataclass(frozen=True)
class RetryAttempted(Event):
    operation: str = ""
    attempt: int = 0
    max_attempts: int = 0
    error: str = ""
    next_delay_seconds: float = 0.0


@dataclass(frozen=True)
class RetryGivenUp(Event):
    operation: str = ""
    attempts: int = 0
    error: str = ""


@dataclass(frozen=True)
class CircuitOpened(Event):
    name: str = ""
    failures: int = 0


@dataclass(frozen=True)
class CircuitReset(Event):
    name: str = ""


# ---------------------------------------------------------------------------
# Bus
# ---------------------------------------------------------------------------
E = TypeVar("E", bound=Event)
Handler = Callable[[Event], Union[None, Awaitable[None]]]


class EventBus:
    """Async-aware in-process pub/sub.

    Usage::

        bus = EventBus()
        bus.subscribe(LectureCompleted, on_lecture_done)
        await bus.publish(LectureCompleted(...))

    ``subscribe`` accepts ``object`` (the base of all events) to receive
    *every* event - useful for a generic logger subscriber.
    """

    _log = logging.getLogger("course_automation.events")

    def __init__(self) -> None:
        # ``DefaultDict[Type, List[Handler]]`` - subscribers per event type.
        self._handlers: DefaultDict[Type[Event], List[Handler]] = defaultdict(list)
        self._global: List[Handler] = []

    def subscribe(self, event_type: Type[Event], handler: Handler) -> None:
        if event_type is Event:
            self._global.append(handler)
        else:
            self._handlers[event_type].append(handler)

    def unsubscribe(self, event_type: Type[Event], handler: Handler) -> None:
        bucket = self._global if event_type is Event else self._handlers.get(event_type, [])
        try:
            bucket.remove(handler)
        except ValueError:
            pass

    async def publish(self, event: Event) -> None:
        """Dispatch ``event`` to every matching subscriber.

        Errors in subscribers are caught and logged so a misbehaving
        listener can never break the publisher.
        """
        targets: List[Handler] = list(self._global)
        targets.extend(self._handlers.get(type(event), []))
        for handler in targets:
            try:
                result = handler(event)
                if inspect.isawaitable(result):
                    await result  # type: ignore[func-returns-value]
            except Exception:  # noqa: BLE001
                self._log.exception(
                    "Event handler %r raised while processing %s",
                    handler,
                    type(event).__name__,
                )

    def publish_nowait(self, event: Event) -> "asyncio.Task[Any]":
        """Schedule a publish without awaiting it. Useful from sync code."""
        return asyncio.ensure_future(self.publish(event))
