"""
infrastructure.selector_engine
==============================

Resolves a ``SelectorIntent`` into a Playwright ``Locator`` by trying
each registered ``SelectorStrategy`` in priority order.

Caching
-------
Once a strategy matches for a given (scope-url, intent) pair we
remember it and try that one first next time.  This both speeds up
repeated lookups and gives us a clean breadcrumb in the logs about
which strategy is winning on this portal.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional, Tuple

from config.selectors import SelectorIntent, SelectorRegistry, SelectorStrategy
from core.exceptions import SelectorNotFoundError
from infrastructure.logging_setup import get_logger

log = get_logger("infrastructure.selector_engine")


def _scope_key(scope: Any) -> str:
    """Best-effort identifier for the scope, for the strategy cache."""
    for attr in ("url", "name"):
        try:
            value = getattr(scope, attr)
            if callable(value):
                value = value()
            if value:
                return f"{attr}:{value}"
        except Exception:  # noqa: BLE001
            continue
    return f"id:{id(scope)}"


class SelectorEngine:
    """Strategy-driven locator resolver."""

    def __init__(
        self,
        registry: SelectorRegistry,
        *,
        default_timeout_ms: int = 1500,
        poll_interval_ms: int = 100,
    ) -> None:
        self._registry = registry
        self._default_timeout = default_timeout_ms
        self._poll = poll_interval_ms / 1000
        # cache: (scope_key, intent) -> winning strategy
        self._winners: Dict[Tuple[str, SelectorIntent], SelectorStrategy] = {}

    # ------------------------------------------------------------------
    async def resolve(
        self,
        scope: Any,
        intent: SelectorIntent,
        *,
        timeout_ms: Optional[int] = None,
    ) -> Optional[Any]:
        """Try each strategy in order; return a Locator or None.

        ``scope`` should expose ``locator()`` / ``get_by_role()`` /
        ``get_by_text()`` (a ``Page``, ``Frame`` or ``Locator``).
        """
        timeout = timeout_ms if timeout_ms is not None else self._default_timeout
        cache_key = (_scope_key(scope), intent)

        ordered_strategies = list(self._registry.strategies_for(intent))
        cached = self._winners.get(cache_key)
        if cached is not None and cached in ordered_strategies:
            ordered_strategies.remove(cached)
            ordered_strategies.insert(0, cached)

        for strategy in ordered_strategies:
            locator = await self._try_strategy(scope, strategy, timeout)
            if locator is not None:
                log.debug(
                    "Intent %s resolved via %s",
                    intent.value,
                    strategy.name,
                )
                self._winners[cache_key] = strategy
                return locator
        return None

    async def resolve_required(
        self,
        scope: Any,
        intent: SelectorIntent,
        *,
        timeout_ms: Optional[int] = None,
    ) -> Any:
        loc = await self.resolve(scope, intent, timeout_ms=timeout_ms)
        if loc is None:
            raise SelectorNotFoundError(
                f"No selector strategy matched for intent {intent.value!r}",
                context={"strategies_tried": len(self._registry.strategies_for(intent))},
            )
        return loc

    # ------------------------------------------------------------------
    async def _try_strategy(
        self,
        scope: Any,
        strategy: SelectorStrategy,
        timeout_ms: int,
    ) -> Optional[Any]:
        """Build the locator and poll briefly for a match."""
        try:
            locator = strategy.build(scope)
        except Exception as exc:  # noqa: BLE001 - strategies should be safe
            log.debug("Strategy %s could not build a locator: %s", strategy, exc)
            return None

        deadline = asyncio.get_event_loop().time() + timeout_ms / 1000
        while True:
            try:
                count = await locator.count()
            except Exception as exc:  # noqa: BLE001
                log.debug("Strategy %s count() raised: %s", strategy, exc)
                return None
            if count > 0:
                return locator
            if asyncio.get_event_loop().time() >= deadline:
                return None
            await asyncio.sleep(self._poll)

    # ------------------------------------------------------------------
    def clear_cache(self) -> None:
        self._winners.clear()
