"""Randomised delays used to break up rhythmic, bot-shaped activity."""

from __future__ import annotations

import asyncio
import random
from typing import Tuple

from config.settings import HumanSettings

# Module-level default - workflows can override by injecting their own
# ``HumanSettings`` and calling these functions with it.
_DEFAULT = HumanSettings()


async def _pause(rng: Tuple[float, float]) -> None:
    lo, hi = rng
    await asyncio.sleep(random.uniform(lo, hi))


async def short_pause(settings: HumanSettings = _DEFAULT) -> None:
    await _pause(settings.short_delay_range)


async def medium_pause(settings: HumanSettings = _DEFAULT) -> None:
    await _pause(settings.medium_delay_range)


async def long_pause(settings: HumanSettings = _DEFAULT) -> None:
    await _pause(settings.long_delay_range)


async def jittered_sleep(seconds: float, jitter: float = 0.3) -> None:
    """Sleep ``seconds`` ± ``jitter * seconds`` (uniform)."""
    delta = seconds * jitter
    await asyncio.sleep(max(0.0, random.uniform(seconds - delta, seconds + delta)))
