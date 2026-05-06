"""
middleware.circuit_breaker
==========================

Standard three-state circuit breaker.

Why?
----
If the portal goes down or the bot is stuck on a broken module, the
retry loop alone keeps thrashing forever - hammering the server,
spinning up the keep-alive watchdog, eating CPU.  A circuit breaker
short-circuits calls once a failure threshold is exceeded so the rest
of the system can decide what to do (skip the module, sleep longer,
exit, ...).

States
------
* ``CLOSED``    - normal operation; failures are counted.
* ``OPEN``      - calls are rejected with ``CircuitOpenError`` until
                  ``reset_timeout`` elapses.
* ``HALF_OPEN`` - a single trial call is allowed.  Success resets to
                  ``CLOSED``; failure flips back to ``OPEN``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Awaitable, Callable, Optional, TypeVar

from core.events import CircuitOpened, CircuitReset, EventBus
from core.exceptions import CircuitOpenError

T = TypeVar("T")
_log = logging.getLogger("course_automation.middleware.circuit_breaker")


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class _Stats:
    consecutive_failures: int = 0
    opened_at: float = 0.0


class CircuitBreaker:
    """Async circuit breaker.

    Usage::

        breaker = CircuitBreaker(name="portal", failure_threshold=5, reset_timeout=60)
        result = await breaker.call(some_async_func, *args)
    """

    def __init__(
        self,
        *,
        name: str = "default",
        failure_threshold: int = 5,
        reset_timeout: float = 60.0,
        event_bus: Optional[EventBus] = None,
        enabled: bool = True,
        time_source: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        self.name = name
        self.failure_threshold = failure_threshold
        self.reset_timeout = reset_timeout
        self._state = CircuitState.CLOSED
        self._stats = _Stats()
        self._lock = asyncio.Lock()
        self._bus = event_bus
        self._enabled = enabled
        self._now = time_source

    # ------------------------------------------------------------------
    @property
    def state(self) -> CircuitState:
        return self._state

    @property
    def is_open(self) -> bool:
        return self._state is CircuitState.OPEN

    # ------------------------------------------------------------------
    async def call(
        self,
        func: Callable[..., Awaitable[T]],
        *args: Any,
        **kwargs: Any,
    ) -> T:
        if not self._enabled:
            return await func(*args, **kwargs)

        await self._maybe_half_open()
        if self._state is CircuitState.OPEN:
            raise CircuitOpenError(
                f"Circuit {self.name!r} is open",
                context={"failures": self._stats.consecutive_failures},
            )

        try:
            result = await func(*args, **kwargs)
        except Exception:
            await self._record_failure()
            raise
        else:
            await self._record_success()
            return result

    # ------------------------------------------------------------------
    async def _maybe_half_open(self) -> None:
        async with self._lock:
            if self._state is not CircuitState.OPEN:
                return
            elapsed = self._now() - self._stats.opened_at
            if elapsed >= self.reset_timeout:
                _log.info(
                    "Circuit %r entering HALF_OPEN after %.1fs cooldown",
                    self.name,
                    elapsed,
                )
                self._state = CircuitState.HALF_OPEN

    async def _record_success(self) -> None:
        async with self._lock:
            if self._state in (CircuitState.HALF_OPEN, CircuitState.OPEN):
                _log.info("Circuit %r: trial call succeeded - closing", self.name)
                self._state = CircuitState.CLOSED
                self._stats = _Stats()
                if self._bus is not None:
                    await self._bus.publish(CircuitReset(name=self.name))
            else:
                self._stats.consecutive_failures = 0

    async def _record_failure(self) -> None:
        async with self._lock:
            self._stats.consecutive_failures += 1
            if self._state is CircuitState.HALF_OPEN:
                _log.warning(
                    "Circuit %r: trial call failed - re-opening", self.name
                )
                self._state = CircuitState.OPEN
                self._stats.opened_at = self._now()
                return
            if self._stats.consecutive_failures >= self.failure_threshold:
                _log.error(
                    "Circuit %r tripped after %d consecutive failures",
                    self.name,
                    self._stats.consecutive_failures,
                )
                self._state = CircuitState.OPEN
                self._stats.opened_at = self._now()
                if self._bus is not None:
                    await self._bus.publish(
                        CircuitOpened(
                            name=self.name,
                            failures=self._stats.consecutive_failures,
                        )
                    )

    # ------------------------------------------------------------------
    def reset(self) -> None:
        """Manually force the circuit back to CLOSED (used in tests / CLI)."""
        self._state = CircuitState.CLOSED
        self._stats = _Stats()
