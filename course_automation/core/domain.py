"""
core.domain
===========

Pure-Python entities that describe the **course graph** the bot walks.

Why dataclasses with hand-written ``to_dict`` / ``from_dict``?
-------------------------------------------------------------
We deliberately avoid ``pydantic`` or ``attrs`` here because:

* the domain layer must have **zero external dependencies** so it can
  be imported by any other layer (or in unit tests) without dragging
  along the whole world;
* schema migrations live in ``infrastructure.persistence`` and want to
  read raw ``dict``s anyway.

Stable IDs
----------
Module / lecture URLs frequently carry session-dependent query strings
("?session=abc123") so we can't use them directly as JSON keys. Instead
we hash *(title, url-path-only)* into a short hex digest.  This way:

* the same lecture keeps the same ID across runs;
* the ID is short enough to read in logs;
* renaming a lecture intentionally generates a new ID (which is what we
  want - it's effectively a new entity).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlsplit


# ---------------------------------------------------------------------------
# Status enum - using ``str`` mixin so values serialise to plain strings
# in JSON without a custom encoder.
# ---------------------------------------------------------------------------
class LectureStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"

    @classmethod
    def parse(cls, raw: Any) -> "LectureStatus":
        """Best-effort parser used by the migration layer."""
        if isinstance(raw, cls):
            return raw
        if isinstance(raw, str):
            try:
                return cls(raw.lower())
            except ValueError:
                pass
        return cls.PENDING


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def stable_id(*parts: str) -> str:
    """Deterministic short hash of arbitrary text parts.

    Strips URL query strings before hashing so session tokens don't
    invalidate IDs across runs.
    """
    cleaned: List[str] = []
    for raw in parts:
        if not raw:
            continue
        text = raw.strip().lower()
        if "://" in text:
            split = urlsplit(text)
            text = f"{split.scheme}://{split.netloc}{split.path}"
        cleaned.append(text)
    digest = hashlib.sha1("||".join(cleaned).encode("utf-8")).hexdigest()
    return digest[:16]


# ---------------------------------------------------------------------------
# Lecture
# ---------------------------------------------------------------------------
@dataclass
class Lecture:
    """A single playable item within a module."""

    id: str
    title: str
    url: str
    status: LectureStatus = LectureStatus.PENDING
    attempts: int = 0
    last_error: Optional[str] = None
    completed_at: Optional[str] = None
    started_at: Optional[str] = None
    duration_seconds: Optional[float] = None

    # ---- mutators (small + intent-revealing) ----------------------------
    def mark_in_progress(self) -> None:
        self.status = LectureStatus.IN_PROGRESS
        self.started_at = _utcnow_iso()
        self.attempts += 1
        self.last_error = None

    def mark_completed(self) -> None:
        self.status = LectureStatus.COMPLETED
        self.completed_at = _utcnow_iso()
        self.last_error = None

    def mark_failed(self, error: str) -> None:
        self.status = LectureStatus.FAILED
        self.last_error = error

    def mark_skipped(self, reason: str) -> None:
        self.status = LectureStatus.SKIPPED
        self.last_error = reason

    def reset_to_pending(self, *, keep_attempts: bool = False) -> None:
        """Used by the recovery service to un-stick interrupted lectures."""
        self.status = LectureStatus.PENDING
        self.started_at = None
        self.completed_at = None
        if not keep_attempts:
            self.attempts = 0

    # ---- queries --------------------------------------------------------
    @property
    def is_terminal(self) -> bool:
        return self.status in (LectureStatus.COMPLETED, LectureStatus.SKIPPED)

    # ---- serialisation --------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "url": self.url,
            "status": self.status.value,
            "attempts": self.attempts,
            "last_error": self.last_error,
            "completed_at": self.completed_at,
            "started_at": self.started_at,
            "duration_seconds": self.duration_seconds,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Lecture":
        return cls(
            id=data["id"],
            title=data.get("title", ""),
            url=data.get("url", ""),
            status=LectureStatus.parse(data.get("status")),
            attempts=int(data.get("attempts", 0)),
            last_error=data.get("last_error"),
            completed_at=data.get("completed_at"),
            started_at=data.get("started_at"),
            duration_seconds=data.get("duration_seconds"),
        )


# ---------------------------------------------------------------------------
# Module
# ---------------------------------------------------------------------------
@dataclass
class Module:
    id: str
    title: str
    url: str
    lectures: Dict[str, Lecture] = field(default_factory=dict)

    def upsert_lecture(self, lecture: Lecture) -> Lecture:
        existing = self.lectures.get(lecture.id)
        if existing is None:
            self.lectures[lecture.id] = lecture
            return lecture
        existing.title = lecture.title or existing.title
        existing.url = lecture.url or existing.url
        return existing

    def __iter__(self) -> Iterator[Lecture]:
        return iter(self.lectures.values())

    @property
    def completed_count(self) -> int:
        return sum(1 for l in self.lectures.values() if l.status == LectureStatus.COMPLETED)

    @property
    def is_done(self) -> bool:
        return all(l.is_terminal for l in self.lectures.values())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "url": self.url,
            "lectures": {lid: lec.to_dict() for lid, lec in self.lectures.items()},
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Module":
        return cls(
            id=data["id"],
            title=data.get("title", ""),
            url=data.get("url", ""),
            lectures={
                lid: Lecture.from_dict(ldata)
                for lid, ldata in (data.get("lectures") or {}).items()
            },
        )
