"""
infrastructure.persistence
==========================

The progress repository, schema migrations, and crash recovery.

What's new vs. the old flat ``progress_tracker.py``
---------------------------------------------------
1. **Repository pattern.** ``JsonLectureRepository`` implements the
   ``LectureRepository`` protocol from ``core.protocols`` so it can be
   swapped for a SQLite/Postgres-backed one without touching workflows.
2. **Schema migrations.** ``MigrationRegistry`` holds ordered functions
   that upgrade a raw ``dict`` from version N → N+1.  On load we walk
   from the file's version up to the current code version.
3. **Backups.** Every successful flush also writes a numbered snapshot
   into ``state_backups/`` (``state_001.json``, ...).  The N most-recent
   snapshots are retained.  If the main ``state.json`` becomes corrupt,
   we fall back to the newest valid backup automatically.
4. **Crash recovery.** ``RecoveryService`` examines the loaded state on
   startup and resets stuck ``IN_PROGRESS`` lectures back to
   ``PENDING`` (recording a note in ``last_error``).
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Optional,
    Tuple,
)

from config.settings import (
    STATE_BACKUPS_DIR,
    STATE_FILE,
    PersistenceSettings,
)
from core.domain import Lecture, LectureStatus, Module
from core.exceptions import PersistenceError
from infrastructure.logging_setup import get_logger

log = get_logger("infrastructure.persistence")


# ===========================================================================
# Schema migrations
# ===========================================================================
@dataclass
class Migration:
    """Single forward migration ``(from_version) → (from_version + 1)``."""

    from_version: int
    description: str
    apply: Callable[[Dict[str, Any]], Dict[str, Any]]


class MigrationRegistry:
    """Holds an ordered list of forward migrations.

    Add a new migration whenever you bump ``PersistenceSettings.schema_version``.
    """

    def __init__(self) -> None:
        self._migrations: Dict[int, Migration] = {}

    def register(self, migration: Migration) -> None:
        if migration.from_version in self._migrations:
            raise PersistenceError(
                f"Duplicate migration from v{migration.from_version}"
            )
        self._migrations[migration.from_version] = migration

    def upgrade(self, data: Dict[str, Any], target: int) -> Dict[str, Any]:
        current = int(data.get("version", 1))
        while current < target:
            mig = self._migrations.get(current)
            if mig is None:
                raise PersistenceError(
                    f"No migration registered from v{current} → v{current + 1}"
                )
            log.info(
                "Applying migration v%d → v%d (%s)",
                mig.from_version,
                mig.from_version + 1,
                mig.description,
            )
            data = mig.apply(data)
            current += 1
            data["version"] = current
        return data


def _v1_to_v2(data: Dict[str, Any]) -> Dict[str, Any]:
    """Add ``id``, ``started_at`` and ``duration_seconds`` to lectures.

    The v1 schema used the dict key as the implicit ID; v2 stores it
    explicitly inside the lecture dict so the domain entity round-trips
    cleanly.
    """
    new_modules: Dict[str, Any] = {}
    for module_id, module_data in (data.get("modules") or {}).items():
        new_lectures: Dict[str, Any] = {}
        for lid, ldata in (module_data.get("lectures") or {}).items():
            ldata = dict(ldata)
            ldata.setdefault("id", lid)
            ldata.setdefault("started_at", None)
            ldata.setdefault("duration_seconds", None)
            new_lectures[lid] = ldata
        module_data = dict(module_data)
        module_data["id"] = module_data.get("id", module_id)
        module_data["lectures"] = new_lectures
        new_modules[module_id] = module_data
    data["modules"] = new_modules
    return data


def default_migration_registry() -> MigrationRegistry:
    reg = MigrationRegistry()
    reg.register(
        Migration(
            from_version=1,
            description="Add explicit lecture IDs and timing fields",
            apply=_v1_to_v2,
        )
    )
    return reg


# ===========================================================================
# Repository
# ===========================================================================
def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class _RepoState:
    started_at: str = field(default_factory=_utcnow_iso)
    modules: Dict[str, Module] = field(default_factory=dict)


class JsonLectureRepository:
    """Atomic JSON repository implementing ``core.protocols.LectureRepository``."""

    def __init__(
        self,
        *,
        path: Path = STATE_FILE,
        backups_dir: Path = STATE_BACKUPS_DIR,
        settings: Optional[PersistenceSettings] = None,
        migration_registry: Optional[MigrationRegistry] = None,
    ) -> None:
        self._path = path
        self._backups_dir = backups_dir
        self._settings = settings or PersistenceSettings()
        self._migrations = migration_registry or default_migration_registry()
        self._lock = RLock()
        self._state = _RepoState()
        self._backups_dir.mkdir(parents=True, exist_ok=True)
        self._load()

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------
    def _load(self) -> None:
        if not self._path.exists():
            log.info("No state file at %s - starting fresh", self._path)
            return

        loaded = self._read_with_recovery()
        if loaded is None:
            log.warning(
                "State file unreadable and no backup recovered - starting fresh"
            )
            return
        try:
            loaded = self._migrations.upgrade(
                loaded, target=self._settings.schema_version
            )
        except PersistenceError as exc:
            log.error("Schema migration failed: %s", exc)
            return

        self._state.started_at = loaded.get("started_at", _utcnow_iso())
        self._state.modules = {
            mid: Module.from_dict(mdata)
            for mid, mdata in (loaded.get("modules") or {}).items()
        }
        log.info(
            "Loaded progress: %d modules / %d completed lectures",
            len(self._state.modules),
            sum(m.completed_count for m in self._state.modules.values()),
        )

    def _read_with_recovery(self) -> Optional[Dict[str, Any]]:
        """Try the main file; fall back to the newest valid backup."""
        candidates = [self._path] + sorted(
            self._backups_dir.glob("state_*.json"), reverse=True
        )
        for candidate in candidates:
            try:
                with candidate.open("r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if not isinstance(data, dict):
                    raise ValueError("not a JSON object")
                if candidate != self._path:
                    log.warning(
                        "Recovered state from backup %s (main file was unreadable)",
                        candidate,
                    )
                return data
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                log.warning("Could not read %s: %s", candidate, exc)
                continue
        return None

    # ------------------------------------------------------------------
    # Flushing + backups
    # ------------------------------------------------------------------
    def flush(self) -> None:
        with self._lock:
            payload = {
                "version": self._settings.schema_version,
                "started_at": self._state.started_at,
                "updated_at": _utcnow_iso(),
                "modules": {
                    mid: mod.to_dict() for mid, mod in self._state.modules.items()
                },
            }
            self._atomic_write(self._path, payload)
            self._rotate_backup(payload)

    def _atomic_write(self, target: Path, payload: Dict[str, Any]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w",
            delete=False,
            encoding="utf-8",
            dir=str(target.parent),
            prefix=f".{target.stem}_",
            suffix=".tmp",
        ) as tmp:
            json.dump(payload, tmp, indent=2, ensure_ascii=False)
            tmp_path = Path(tmp.name)
        try:
            os.replace(tmp_path, target)
        except OSError as exc:
            tmp_path.unlink(missing_ok=True)
            raise PersistenceError(
                f"Could not commit write to {target}", context={"error": str(exc)}
            ) from exc

    def _rotate_backup(self, payload: Dict[str, Any]) -> None:
        """Keep the N most recent snapshots in ``state_backups/``."""
        keep = max(1, self._settings.backup_count)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        target = self._backups_dir / f"state_{ts}.json"
        try:
            self._atomic_write(target, payload)
        except PersistenceError as exc:
            log.warning("Could not write backup snapshot: %s", exc)
            return
        # Trim oldest beyond ``keep``.
        snapshots = sorted(self._backups_dir.glob("state_*.json"))
        to_drop = snapshots[: max(0, len(snapshots) - keep)]
        for old in to_drop:
            try:
                old.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------------
    # Mutators
    # ------------------------------------------------------------------
    def upsert_module(self, module_id: str, title: str, url: str) -> Module:
        with self._lock:
            module = self._state.modules.get(module_id)
            if module is None:
                module = Module(id=module_id, title=title, url=url)
                self._state.modules[module_id] = module
            else:
                module.title = title or module.title
                module.url = url or module.url
            self.flush()
            return module

    def upsert_lecture(
        self,
        module_id: str,
        lecture_id: str,
        title: str,
        url: str,
    ) -> Lecture:
        with self._lock:
            module = self._state.modules.setdefault(
                module_id, Module(id=module_id, title=module_id, url="")
            )
            lec = module.lectures.get(lecture_id)
            if lec is None:
                lec = Lecture(id=lecture_id, title=title, url=url)
                module.lectures[lecture_id] = lec
            else:
                lec.title = title or lec.title
                lec.url = url or lec.url
            self.flush()
            return lec

    def update_lecture(self, module_id: str, lecture: Lecture) -> None:
        """Replace the stored lecture with the (mutated) instance."""
        with self._lock:
            module = self._state.modules.get(module_id)
            if module is None:
                raise PersistenceError(
                    "Unknown module", context={"module_id": module_id}
                )
            module.lectures[lecture.id] = lecture
            self.flush()

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    def get_module(self, module_id: str) -> Optional[Module]:
        with self._lock:
            return self._state.modules.get(module_id)

    def list_modules(self) -> Iterable[Module]:
        with self._lock:
            return list(self._state.modules.values())

    def is_completed(self, module_id: str, lecture_id: str) -> bool:
        with self._lock:
            module = self._state.modules.get(module_id)
            if module is None:
                return False
            lec = module.lectures.get(lecture_id)
            return lec is not None and lec.status == LectureStatus.COMPLETED

    def failed_lectures(self) -> Iterable[Tuple[str, Lecture]]:
        with self._lock:
            for mid, mod in self._state.modules.items():
                for lec in mod:
                    if lec.status == LectureStatus.FAILED:
                        yield mid, lec

    def in_progress_lectures(self) -> Iterable[Tuple[str, Lecture]]:
        with self._lock:
            for mid, mod in self._state.modules.items():
                for lec in mod:
                    if lec.status == LectureStatus.IN_PROGRESS:
                        yield mid, lec

    def summary(self) -> str:
        with self._lock:
            modules = list(self._state.modules.values())
            total_lectures = sum(len(m.lectures) for m in modules)
            completed = sum(m.completed_count for m in modules)
            failed = sum(
                1
                for m in modules
                for l in m.lectures.values()
                if l.status == LectureStatus.FAILED
            )
            return (
                f"{completed}/{total_lectures} lectures completed "
                f"across {len(modules)} modules ({failed} failed)"
            )

    # ------------------------------------------------------------------
    # Maintenance
    # ------------------------------------------------------------------
    def reset_failed_to_pending(self) -> int:
        """Flip every FAILED lecture back to PENDING.  Returns the count."""
        count = 0
        with self._lock:
            for _mid, mod in self._state.modules.items():
                for lec in mod:
                    if lec.status == LectureStatus.FAILED:
                        lec.reset_to_pending(keep_attempts=True)
                        count += 1
            if count:
                self.flush()
        return count

    def purge(self) -> None:
        """Wipe in-memory state and remove on-disk artefacts."""
        with self._lock:
            self._state = _RepoState()
            for f in (self._path,):
                try:
                    f.unlink(missing_ok=True)
                except OSError:
                    pass
            for backup in self._backups_dir.glob("state_*.json"):
                try:
                    backup.unlink()
                except OSError:
                    pass

    def take_manual_snapshot(self, label: str) -> Path:
        """Write an extra labelled backup (used pre-destructive operations)."""
        with self._lock:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            target = self._backups_dir / f"snapshot_{ts}_{label}.json"
            payload = {
                "version": self._settings.schema_version,
                "started_at": self._state.started_at,
                "updated_at": _utcnow_iso(),
                "modules": {
                    mid: mod.to_dict() for mid, mod in self._state.modules.items()
                },
            }
            self._atomic_write(target, payload)
            return target


# ===========================================================================
# Recovery service
# ===========================================================================
class RecoveryService:
    """Run-once startup checks that put the repo into a clean state."""

    def __init__(
        self,
        repository: JsonLectureRepository,
        *,
        settings: Optional[PersistenceSettings] = None,
    ) -> None:
        self._repo = repository
        self._settings = settings or PersistenceSettings()

    def run(self) -> None:
        """Reset stuck IN_PROGRESS lectures back to PENDING and snapshot."""
        if not self._settings.reset_in_progress_on_startup:
            return

        stuck: List[Tuple[str, Lecture]] = list(self._repo.in_progress_lectures())
        if not stuck:
            log.info("Recovery: no in-progress lectures to reset")
            return

        log.warning(
            "Recovery: resetting %d lectures stuck in IN_PROGRESS", len(stuck)
        )
        # Snapshot before mutating so the operator can inspect the
        # "as-was" state if the recovery is misjudging something.
        try:
            backup_path = self._repo.take_manual_snapshot("pre_recovery")
            log.info("Pre-recovery snapshot saved to %s", backup_path)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not take pre-recovery snapshot: %s", exc)

        for module_id, lec in stuck:
            note = (
                f"Recovered after interruption at {_utcnow_iso()} "
                f"(was IN_PROGRESS, attempts={lec.attempts})"
            )
            lec.last_error = note
            lec.reset_to_pending(keep_attempts=True)
            self._repo.update_lecture(module_id, lec)
        log.info("Recovery: reset complete - %d lectures back to PENDING", len(stuck))


__all__ = [
    "JsonLectureRepository",
    "Migration",
    "MigrationRegistry",
    "RecoveryService",
    "default_migration_registry",
]


# Internal: ensure shutil is referenced (placeholder for future archive helpers).
_ = shutil  # noqa: F841 - kept intentionally for future expansion
