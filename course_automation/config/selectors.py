"""
config.selectors
================

A registry of "selector intents" + a strategy hierarchy that resolves
each intent to a Playwright ``Locator``.

Why?
----
Hand-coded CSS selectors are the **single biggest source of breakage**
when a course portal redesigns its HTML.  The old code addressed this
with flat tuples of fallback selectors.  This is the same idea wearing
a tie:

* ``SelectorIntent`` is an enum of *named, semantic* lookups
  (``MODULE_CARDS``, ``VIDEO_PLAYER``, ``MARK_COMPLETE_BUTTON``, ...).
* ``SelectorStrategy`` is the strategy interface; concrete strategies
  encapsulate "how" - CSS, ARIA role, text content, data attribute,
  XPath.
* ``SelectorRegistry`` is a mapping from intent → ordered list of
  strategies. The ``SelectorEngine`` (in ``infrastructure``) runs each
  one until something matches.

Adding support for a new portal becomes "register a new strategy for
this intent" instead of "find every grep hit and patch it".
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, List, Optional

from core.exceptions import ConfigurationError


# ---------------------------------------------------------------------------
# Intent enum
# ---------------------------------------------------------------------------
class SelectorIntent(str, Enum):
    """The vocabulary of *what* we're looking for, not *how*."""

    MODULE_CARDS = "module_cards"
    LECTURE_CARDS = "lecture_cards"
    COMPLETED_INDICATOR = "completed_indicator"
    VIDEO_PLAYER = "video_player"
    MARK_COMPLETE_BUTTON = "mark_complete_button"
    NEXT_LECTURE_BUTTON = "next_lecture_button"
    LOGGED_IN_INDICATOR = "logged_in_indicator"
    LOGIN_FORM_INDICATOR = "login_form_indicator"
    COOKIE_BANNER = "cookie_banner"


# ---------------------------------------------------------------------------
# Strategy hierarchy
# ---------------------------------------------------------------------------
class SelectorStrategy(ABC):
    """Resolves an intent within a Playwright scope.

    A *scope* is anything with a ``.locator()`` method - typically a
    ``Page``, ``Frame``, or another ``Locator``.
    """

    name: str = "abstract"

    @abstractmethod
    def build(self, scope: Any) -> Any:
        """Return a Playwright Locator (NOT awaited).

        Returning a locator without awaiting lets the engine probe with
        ``count()`` / ``wait_for()`` based on the caller's needs.
        """

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} {self.name!r}>"


@dataclass
class CssStrategy(SelectorStrategy):
    selector: str
    description: str = ""

    def __post_init__(self) -> None:
        self.name = self.description or self.selector

    def build(self, scope: Any) -> Any:
        return scope.locator(self.selector)


@dataclass
class XPathStrategy(SelectorStrategy):
    xpath: str
    description: str = ""

    def __post_init__(self) -> None:
        self.name = self.description or f"xpath={self.xpath}"

    def build(self, scope: Any) -> Any:
        return scope.locator(f"xpath={self.xpath}")


@dataclass
class TextStrategy(SelectorStrategy):
    text: str
    exact: bool = False
    tag: Optional[str] = None

    def __post_init__(self) -> None:
        op = "=" if self.exact else "*="
        self.name = f"text{op}{self.text!r}"

    def build(self, scope: Any) -> Any:
        if self.tag:
            sel = f'{self.tag}:has-text({self.text!r})'
            return scope.locator(sel)
        # ``getByText`` is Playwright's first-class accessibility-aware
        # text selector; respects exact/partial via the ``exact`` flag.
        return scope.get_by_text(self.text, exact=self.exact)


@dataclass
class RoleStrategy(SelectorStrategy):
    """Playwright's ARIA role selector.  Most resilient to DOM rewrites."""

    role: str
    name_pattern: Optional[str] = None  # accessible name regex

    def __post_init__(self) -> None:
        self.name = f"role={self.role}" + (
            f" name~={self.name_pattern!r}" if self.name_pattern else ""
        )

    def build(self, scope: Any) -> Any:
        if self.name_pattern is not None:
            import re

            return scope.get_by_role(
                self.role, name=re.compile(self.name_pattern, re.I)
            )
        return scope.get_by_role(self.role)


@dataclass
class DataAttrStrategy(SelectorStrategy):
    """Match ``[data-<attr>="<value>"]`` (or just ``[data-<attr>]`` if no value)."""

    attr: str
    value: Optional[str] = None
    contains: bool = False

    def __post_init__(self) -> None:
        if self.value is None:
            self.name = f"[data-{self.attr}]"
        else:
            op = "*=" if self.contains else "="
            self.name = f"[data-{self.attr}{op}{self.value!r}]"

    def build(self, scope: Any) -> Any:
        if self.value is None:
            sel = f"[data-{self.attr}]"
        elif self.contains:
            sel = f'[data-{self.attr}*="{self.value}"]'
        else:
            sel = f'[data-{self.attr}="{self.value}"]'
        return scope.locator(sel)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------
class SelectorRegistry:
    """Ordered mapping of intent → strategies, with a copy-and-tweak API."""

    def __init__(self) -> None:
        self._map: dict[SelectorIntent, List[SelectorStrategy]] = {
            intent: [] for intent in SelectorIntent
        }

    # -------- mutation --------
    def register(
        self,
        intent: SelectorIntent,
        strategy: SelectorStrategy,
        *,
        priority: bool = False,
    ) -> None:
        """Add a strategy.  ``priority=True`` puts it at the front."""
        bucket = self._map.setdefault(intent, [])
        if priority:
            bucket.insert(0, strategy)
        else:
            bucket.append(strategy)

    def register_many(
        self,
        intent: SelectorIntent,
        strategies: Iterable[SelectorStrategy],
    ) -> None:
        for s in strategies:
            self.register(intent, s)

    def clear(self, intent: SelectorIntent) -> None:
        self._map[intent] = []

    # -------- lookup --------
    def strategies_for(self, intent: SelectorIntent) -> List[SelectorStrategy]:
        try:
            return list(self._map[intent])
        except KeyError as exc:
            raise ConfigurationError(
                f"No strategies registered for intent {intent.value!r}"
            ) from exc

    # -------- introspection --------
    def __repr__(self) -> str:  # pragma: no cover
        lines = ["SelectorRegistry("]
        for intent in SelectorIntent:
            strategies = self._map.get(intent, [])
            lines.append(f"  {intent.value}: {len(strategies)} strategies")
        lines.append(")")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Default registry
# ---------------------------------------------------------------------------
def default_registry() -> SelectorRegistry:
    """Returns the baked-in defaults for a generic CIE/TCS-style portal.

    Strategies are listed from most-specific to least-specific.  The
    engine tries them in order and stops at the first one that matches.
    """
    r = SelectorRegistry()

    # ---- module cards ----
    r.register_many(
        SelectorIntent.MODULE_CARDS,
        [
            DataAttrStrategy("testid", "module-card"),
            DataAttrStrategy("test", "module-card"),
            DataAttrStrategy("module-id"),
            CssStrategy('article[class*="module" i]', "article.module"),
            CssStrategy('div[class*="module-card" i]', "div.module-card"),
            CssStrategy('a[href*="/module"]', "anchor href=/module"),
            CssStrategy('a[href*="/course/"]', "anchor href=/course/"),
            RoleStrategy("link", name_pattern=r"^module\s*\d+"),
        ],
    )

    # ---- lecture cards ----
    r.register_many(
        SelectorIntent.LECTURE_CARDS,
        [
            DataAttrStrategy("testid", "lecture-card"),
            DataAttrStrategy("lecture-id"),
            CssStrategy('a[href*="/lecture"]', "anchor href=/lecture"),
            CssStrategy('a[href*="/lesson"]', "anchor href=/lesson"),
            CssStrategy('a[href*="/video"]', "anchor href=/video"),
            CssStrategy('li[class*="lecture" i]', "li.lecture"),
            CssStrategy('li[class*="lesson" i]', "li.lesson"),
            RoleStrategy("listitem"),
        ],
    )

    # ---- completed indicator (relative to a lecture card) ----
    r.register_many(
        SelectorIntent.COMPLETED_INDICATOR,
        [
            DataAttrStrategy("completed", "true"),
            CssStrategy('[aria-label*="completed" i]', "aria completed"),
            CssStrategy('svg[class*="completed" i]', "svg.completed"),
            CssStrategy('i[class*="check" i]', "i.check"),
            TextStrategy("Completed"),
            TextStrategy("✓", exact=False),
        ],
    )

    # ---- HTML5 video player ----
    r.register_many(
        SelectorIntent.VIDEO_PLAYER,
        [
            CssStrategy("video", "html5-video"),
        ],
    )

    # ---- mark-complete button ----
    r.register_many(
        SelectorIntent.MARK_COMPLETE_BUTTON,
        [
            DataAttrStrategy("action", "mark-complete"),
            DataAttrStrategy("testid", "mark-complete"),
            RoleStrategy("button", name_pattern=r"mark.*complete"),
            TextStrategy("Mark as complete", tag="button"),
            TextStrategy("Mark complete", tag="button"),
            TextStrategy("Complete", tag="button", exact=True),
        ],
    )

    # ---- next-lecture button ----
    r.register_many(
        SelectorIntent.NEXT_LECTURE_BUTTON,
        [
            DataAttrStrategy("action", "next"),
            DataAttrStrategy("testid", "next-lecture"),
            RoleStrategy("link", name_pattern=r"next\s+lecture"),
            RoleStrategy("button", name_pattern=r"^next$"),
            TextStrategy("Next lecture", tag="a"),
            TextStrategy("Next", tag="button", exact=True),
        ],
    )

    # ---- login state indicators ----
    r.register_many(
        SelectorIntent.LOGGED_IN_INDICATOR,
        [
            DataAttrStrategy("testid", "user-menu"),
            CssStrategy('a:has-text("Logout")', "anchor Logout"),
            CssStrategy('a:has-text("Sign out")', "anchor Sign out"),
            CssStrategy('button:has-text("Sign out")', "button Sign out"),
            CssStrategy('a:has-text("My profile")', "anchor My profile"),
        ],
    )

    r.register_many(
        SelectorIntent.LOGIN_FORM_INDICATOR,
        [
            CssStrategy('input[type="password"]', "password input"),
            CssStrategy('button:has-text("Sign in")', "button Sign in"),
            CssStrategy('a:has-text("Sign in")', "anchor Sign in"),
            CssStrategy('button:has-text("Log in")', "button Log in"),
        ],
    )

    # ---- cookie banner (often blocks clicks) ----
    r.register_many(
        SelectorIntent.COOKIE_BANNER,
        [
            DataAttrStrategy("testid", "cookie-banner"),
            CssStrategy('button:has-text("Accept all")', "Accept all button"),
            CssStrategy('button:has-text("Accept cookies")', "Accept cookies"),
            CssStrategy('[id*="cookie" i] button', "cookie banner button"),
        ],
    )

    return r
