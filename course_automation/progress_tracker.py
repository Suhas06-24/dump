"""
progress_tracker.py
===================

Persistence layer for "what have we already done?".

Why?
----
Long automation runs WILL crash. The OS will reboot, the network will
hiccup, the portal will throw a 500. We must never lose track of which
lectures are completed because re-watching them costs hours.

Design
------
* Single JSON file (``state.json``) at the project root.
* Atomic writes via ``os.replace`` so a crash mid-write cannot corrupt it.
* In-memory copy held by the tracker; flushed on every change.

Schema
------
```json
{
    "version": 1,
    "started_at": "2026-05-06T14:00:00",
    "updated_at": "2026-05-06T14:30:00",
    "modules": {
        "<module-id>": {
            "title": "Algebra",
            "url": "https://...",
            "lectures": {
                "<lecture-id>": {
                    "title": "Polynomials",
                    "url": "https://...",
                    "status": "completed | failed | in_progress | pending",
                    "attempts": 2,
                    "last_error": null,
                    "completed_at": "..."
                }
            }
        }
    }
}
```
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from threading import RLock
from typing import Any, Dict, Iterable, Optional

from config import STATE_FILE
from logger import get_logger

log = get_logger(__name__)


STATUS_PENDING = "pending"
STATUS_IN_PROGRESS = "in_progress"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"


@dataclass
class LectureRecord:
    title: str
    url: str
    status: str = STATUS_PENDING
    attempts: int = 0
    last_error: Optional[str] = None
    completed_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "url": self.url,
            "status": self.status,
            "attempts": self.attempts,
            "last_error": self.last_error,
            "completed_at": self.completed_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LectureRecord":
        return cls(
            title=data.get("title", ""),
            url=data.get("url", ""),
            status=data.get("status", STATUS_PENDING),
            attempts=int(data.get("attempts", 0)),
            last_error=data.get("last_error"),
            completed_at=data.get("completed_at"),
        )


@dataclass
class ModuleRecord:
    title: str
    url: str
    lectures: Dict[str, LectureRecord] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "url": self.url,
            "lectures": {k: v.to_dict() for k, v in self.lectures.items()},
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ModuleRecord":
        return cls(
            title=data.get("title", ""),
            url=data.get("url", ""),
            lectures={
                k: LectureRecord.from_dict(v)
                for k, v in (data.get("lectures") or {}).items()
            },
        )


class ProgressTracker:
    """Thread-safe (and async-safe) JSON-backed progress store."""

    SCHEMA_VERSION = 1

    def __init__(self, path: Path = STATE_FILE) -> None:
        self.path = path
        self._lock = RLock()
        self._modules: Dict[str, ModuleRecord] = {}
        self._started_at: str = datetime.utcnow().isoformat(timespec="seconds")
        self._load()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _load(self) -> None:
        if not self.path.exists():
            log.info("No existing state file - starting fresh")
            return
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("Could not read %s (%s) - starting fresh", self.path, exc)
            return

        version = data.get("version", 0)
        if version != self.SCHEMA_VERSION:
            log.warning(
                "State file version mismatch (file=%s, code=%s); attempting best-effort load",
                version,
                self.SCHEMA_VERSION,
            )

        self._started_at = data.get("started_at", self._started_at)
        self._modules = {
            k: ModuleRecord.from_dict(v)
            for k, v in (data.get("modules") or {}).items()
        }
        log.info(
            "Loaded progress: %d modules, %d completed lectures",
            len(self._modules),
            self.completed_count(),
        )

    def _flush(self) -> None:
        """Write the in-memory state atomically.

        ``tempfile.NamedTemporaryFile`` + ``os.replace`` guarantees that
        readers either see the old file or the new file, never a
        half-written one.
        """
        payload = {
            "version": self.SCHEMA_VERSION,
            "started_at": self._started_at,
            "updated_at": datetime.utcnow().isoformat(timespec="seconds"),
            "modules": {k: v.to_dict() for k, v in self._modules.items()},
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # ``delete=False`` because we move the file ourselves.
        with tempfile.NamedTemporaryFile(
            "w",
            delete=False,
            encoding="utf-8",
            dir=str(self.path.parent),
            prefix=".state_",
            suffix=".tmp",
        ) as tmp:
            json.dump(payload, tmp, indent=2, ensure_ascii=False)
            tmp_path = Path(tmp.name)
        os.replace(tmp_path, self.path)

    # ------------------------------------------------------------------
    # Mutators - all guarded by the lock
    # ------------------------------------------------------------------
    def upsert_module(self, module_id: str, title: str, url: str) -> ModuleRecord:
        with self._lock:
            mod = self._modules.get(module_id)
            if mod is None:
                mod = ModuleRecord(title=title, url=url)
                self._modules[module_id] = mod
            else:
                mod.title = title or mod.title
                mod.url = url or mod.url
            self._flush()
            return mod

    def upsert_lecture(
        self,
        module_id: str,
        lecture_id: str,
        title: str,
        url: str,
    ) -> LectureRecord:
        with self._lock:
            mod = self._modules.setdefault(
                module_id, ModuleRecord(title=module_id, url="")
            )
            lec = mod.lectures.get(lecture_id)
            if lec is None:
                lec = LectureRecord(title=title, url=url)
                mod.lectures[lecture_id] = lec
            else:
                lec.title = title or lec.title
                lec.url = url or lec.url
            self._flush()
            return lec

    def mark_status(
        self,
        module_id: str,
        lecture_id: str,
        status: str,
        *,
        error: Optional[str] = None,
    ) -> None:
        with self._lock:
            try:
                lec = self._modules[module_id].lectures[lecture_id]
            except KeyError:
                log.warning(
                    "mark_status() called for unknown %s/%s", module_id, lecture_id
                )
                return
            lec.status = status
            if status == STATUS_FAILED:
                lec.last_error = error
                lec.attempts += 1
            elif status == STATUS_COMPLETED:
                lec.completed_at = datetime.utcnow().isoformat(timespec="seconds")
                lec.last_error = None
            elif status == STATUS_IN_PROGRESS:
                lec.attempts += 1
            self._flush()

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    def is_completed(self, module_id: str, lecture_id: str) -> bool:
        with self._lock:
            try:
                return (
                    self._modules[module_id].lectures[lecture_id].status
                    == STATUS_COMPLETED
                )
            except KeyError:
                return False

    def completed_count(self) -> int:
        with self._lock:
            return sum(
                1
                for m in self._modules.values()
                for l in m.lectures.values()
                if l.status == STATUS_COMPLETED
            )

    def failed_lectures(self) -> Iterable[tuple[str, str, LectureRecord]]:
        with self._lock:
            for mid, mod in self._modules.items():
                for lid, lec in mod.lectures.items():
                    if lec.status == STATUS_FAILED:
                        yield mid, lid, lec

    def summary(self) -> str:
        with self._lock:
            total_modules = len(self._modules)
            total_lectures = sum(len(m.lectures) for m in self._modules.values())
            done = self.completed_count()
            failed = sum(
                1
                for m in self._modules.values()
                for l in m.lectures.values()
                if l.status == STATUS_FAILED
            )
            return (
                f"{done}/{total_lectures} lectures completed "
                f"across {total_modules} modules ({failed} failed)"
            )
