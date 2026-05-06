"""
middleware.retry
================

A composable retry policy + executor.

Why not ``tenacity``?
---------------------
Tenacity is a fine library, but adopting it forces every other layer
to learn its decorators and exception types.  We want our own narrow,
typed seam:

* ``BackoffStrategy``           - pluggable wait calculation.
* ``RetryPolicy``               - declarative bundle of "max attempts +
                                  backoff + which exceptions count +
                                  hooks to fire on each attempt".
* ``RetryExecutor``             - imperative API:
                                  ``await executor.run(coro_func, *a)``.
* ``retry_async(policy)``       - decorator sugar over ``RetryExecutor``.
* event-bus integration         - publishes ``RetryAttempted`` /
                                  ``RetryGivenUp`` so dashboards can
                                  observe retry storms.

The executor is the canonical entry point - the decorator is just a
wrapper.  Any place that needs retries can take a ``RetryPolicy`` in
its constructor and pass it to ``RetryExecutor`` per call.  This makes
the policy *visible* in the code's structure, which in turn makes it
easy to find & change.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import random
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import (
    Any,
    Awaitable,
    Callable,
    Optional,
    Tuple,
    Type,
    TypeVar,
)

from core.events import EventBus, RetryAttempted, RetryGivenUp

T = TypeVar("T")
_log = logging.getLogger("course_automation.middleware.retry")


# ---------------------------------------------------------------------------
# Backoff strategies
# ---------------------------------------------------------------------------
class BackoffStrategy(ABC):
    """Decides how long to wait before retry attempt #N."""

    @abstractmethod
    def delay(self, attempt: int) -> float:
        """Return seconds to sleep BEFORE attempt ``attempt`` (1-indexed)."""


@dataclass
class ConstantBackoff(BackoffStrategy):
    seconds: float = 1.0

    def delay(self, attempt: int) -> float:  # noqa: ARG002
        return self.seconds


@dataclass
class LinearBackoff(BackoffStrategy):
    base: float = 1.0
    max_delay: float = 30.0

    def delay(self, attempt: int) -> float:
        return min(self.base * attempt, self.max_delay)


@dataclass
class ExponentialBackoff(BackoffStrategy):
    """``delay = min(base * factor ** (attempt - 1), max_delay)`` with jitter."""

    base: float = 1.0
    factor: float = 2.0
    max_delay: float = 30.0
    jitter: float = 0.0  # ±jitter * delay

    def delay(self, attempt: int) -> float:
        raw = self.base * (self.factor ** max(0, attempt - 1))
        raw = min(raw, self.max_delay)
        if self.jitter > 0:
            wobble = raw * self.jitter
            raw = raw + random.uniform(-wobble, wobble)
        return max(0.0, raw)


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------
ExceptionTuple = Tuple[Type[BaseException], ...]


@dataclass
class RetryPolicy:
    """Bundles "how to retry"."""

    name: str = "default"
    max_attempts: int = 3
    backoff: BackoffStrategy = field(
        default_factory=lambda: ExponentialBackoff(base=2.0, factor=2.0, max_delay=30.0, jitter=0.25)
    )
    # Which exceptions trigger a retry.
    retry_on: ExceptionTuple = (Exception,)
    # Which exceptions short-circuit the retry loop (re-raised immediately).
    give_up_on: ExceptionTuple = ()
    # Optional pre-attempt predicate; return False to skip the call entirely.
    should_attempt: Optional[Callable[[int], bool]] = None

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------
class RetryExecutor:
    """Runs a coroutine under a ``RetryPolicy``.

    Usage::

        executor = RetryExecutor(policy, event_bus=bus, name="open-lecture")
        result = await executor.run(open_lecture, url, log_ctx)
    """

    def __init__(
        self,
        policy: RetryPolicy,
        *,
        event_bus: Optional[EventBus] = None,
        operation: Optional[str] = None,
    ) -> None:
        self.policy = policy
        self._bus = event_bus
        self._operation = operation or policy.name

    async def run(
        self,
        func: Callable[..., Awaitable[T]],
        *args: Any,
        **kwargs: Any,
    ) -> T:
        last_exc: BaseException | None = None
        for attempt in range(1, self.policy.max_attempts + 1):
            if self.policy.should_attempt and not self.policy.should_attempt(attempt):
                _log.info(
                    "Retry policy %r vetoed attempt %d/%d for %s",
                    self.policy.name,
                    attempt,
                    self.policy.max_attempts,
                    self._operation,
                )
                break
            try:
                return await func(*args, **kwargs)
            except self.policy.give_up_on as exc:
                _log.warning(
                    "%s raised non-retryable %s; giving up immediately: %s",
                    self._operation,
                    type(exc).__name__,
                    exc,
                )
                await self._publish_giveup(attempt, exc)
                raise
            except self.policy.retry_on as exc:
                last_exc = exc
                if attempt >= self.policy.max_attempts:
                    _log.error(
                        "%s failed after %d attempts: %s",
                        self._operation,
                        attempt,
                        exc,
                    )
                    await self._publish_giveup(attempt, exc)
                    raise
                wait = self.policy.backoff.delay(attempt)
                _log.warning(
                    "%s attempt %d/%d failed (%s); retrying in %.2fs",
                    self._operation,
                    attempt,
                    self.policy.max_attempts,
                    type(exc).__name__,
                    wait,
                )
                await self._publish_attempt(attempt, exc, wait)
                await asyncio.sleep(wait)
        # Defensive - this is reachable only if ``should_attempt`` vetoes
        # every attempt.
        if last_exc is not None:
            raise last_exc
        raise RuntimeError(f"Retry loop for {self._operation} exited without running")

    async def _publish_attempt(
        self, attempt: int, exc: BaseException, wait: float
    ) -> None:
        if self._bus is None:
            return
        await self._bus.publish(
            RetryAttempted(
                operation=self._operation,
                attempt=attempt,
                max_attempts=self.policy.max_attempts,
                error=f"{type(exc).__name__}: {exc}",
                next_delay_seconds=wait,
            )
        )

    async def _publish_giveup(self, attempt: int, exc: BaseException) -> None:
        if self._bus is None:
            return
        await self._bus.publish(
            RetryGivenUp(
                operation=self._operation,
                attempts=attempt,
                error=f"{type(exc).__name__}: {exc}",
            )
        )


# ---------------------------------------------------------------------------
# Decorator sugar
# ---------------------------------------------------------------------------
def retry_async(
    policy: RetryPolicy,
    *,
    event_bus: Optional[EventBus] = None,
    operation: Optional[str] = None,
) -> Callable[[Callable[..., Awaitable[T]]], Callable[..., Awaitable[T]]]:
    """Decorator that wraps an async function in a ``RetryExecutor``.

    Prefer the explicit ``RetryExecutor(...).run(func, ...)`` form when
    the policy is dynamic (e.g. depends on a circuit breaker state).
    """

    def decorator(func: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        op = operation or func.__name__

        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> T:
            executor = RetryExecutor(policy, event_bus=event_bus, operation=op)
            return await executor.run(func, *args, **kwargs)

        return wrapper

    return decorator
