"""
core.protocols
==============

Structural typing seams that let us swap implementations.

We use ``typing.Protocol`` (PEP 544) instead of ABCs because:

* Concrete classes don't need to inherit from the protocol; duck typing
  is enough.  Tests can construct simple stand-ins without ceremony.
* The dependency arrows still point INWARD toward the core layer - the
  infrastructure layer implements protocols defined here.

If you've never seen ``Protocol`` before: it's "structural typing" -
think TypeScript interfaces.  Anything with the same method signatures
*is* a valid implementation as far as the type checker is concerned.
"""

from __future__ import annotations

from datetime import datetime
from typing import (
    Any,
    Iterable,
    Optional,
    Protocol,
    Tuple,
    runtime_checkable,
)


# ---------------------------------------------------------------------------
# Clock
# ---------------------------------------------------------------------------
@runtime_checkable
class Clock(Protocol):
    """Indirection for time so tests can fake delays / deadlines."""

    def now(self) -> datetime: ...
    def monotonic(self) -> float: ...
    async def sleep(self, seconds: float) -> None: ...


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------
@runtime_checkable
class LectureRepository(Protocol):
    """Persistence boundary for the course graph.

    Implementations:
        * ``infrastructure.persistence.JsonLectureRepository``  - default
        * ``InMemoryLectureRepository`` - useful for tests
        * Future: SQLite, Postgres...
    """

    def get_module(self, module_id: str) -> Optional["Any"]: ...
    def list_modules(self) -> Iterable["Any"]: ...
    def upsert_module(self, module_id: str, title: str, url: str) -> "Any": ...
    def upsert_lecture(
        self,
        module_id: str,
        lecture_id: str,
        title: str,
        url: str,
    ) -> "Any": ...
    def update_lecture(self, module_id: str, lecture: "Any") -> None: ...
    def is_completed(self, module_id: str, lecture_id: str) -> bool: ...
    def failed_lectures(self) -> Iterable[Tuple[str, "Any"]]: ...
    def in_progress_lectures(self) -> Iterable[Tuple[str, "Any"]]: ...
    def summary(self) -> str: ...
    def flush(self) -> None: ...


# ---------------------------------------------------------------------------
# Browser
# ---------------------------------------------------------------------------
@runtime_checkable
class BrowserSessionProtocol(Protocol):
    """Wraps the lifecycle of a single Playwright browser context."""

    @property
    def page(self) -> Any: ...

    async def start(self) -> None: ...
    async def close(self) -> None: ...
    async def screenshot(self, label: str) -> Optional[Any]: ...


# ---------------------------------------------------------------------------
# Selector engine
# ---------------------------------------------------------------------------
@runtime_checkable
class SelectorEngineProtocol(Protocol):
    """Resolves abstract selector intents into Playwright Locators."""

    async def resolve(
        self,
        scope: Any,
        intent: Any,
        *,
        timeout_ms: Optional[int] = None,
    ) -> Optional[Any]: ...

    async def resolve_required(
        self,
        scope: Any,
        intent: Any,
        *,
        timeout_ms: Optional[int] = None,
    ) -> Any: ...
