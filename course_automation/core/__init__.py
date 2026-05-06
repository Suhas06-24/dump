"""
core
====

Pure domain layer.  No I/O, no Playwright, no JSON.  The other layers
(infrastructure, middleware, workflows) all depend INWARD on this one,
never the other way around.

Re-exports the public surface so callers can write::

    from core import Lecture, LectureStatus, EventBus
"""

from core.domain import (
    Lecture,
    LectureStatus,
    Module,
    stable_id,
)
from core.events import (
    CircuitOpened,
    CircuitReset,
    Event,
    EventBus,
    LectureCompleted,
    LectureFailed,
    LectureSkipped,
    LectureStarted,
    ModuleFinished,
    ModuleStarted,
    RetryAttempted,
    RetryGivenUp,
    RunFinished,
    RunStarted,
)
from core.exceptions import (
    BrowserError,
    BrowserSessionExpiredError,
    CircuitOpenError,
    ConfigurationError,
    CourseAutomationError,
    LoginRequiredError,
    PersistenceError,
    SelectorNotFoundError,
    VideoError,
    VideoNotFoundError,
    VideoStalledError,
    VideoTimeoutError,
    WorkflowError,
)
from core.protocols import (
    BrowserSessionProtocol,
    Clock,
    LectureRepository,
    SelectorEngineProtocol,
)

__all__ = [
    # Domain entities
    "Lecture",
    "LectureStatus",
    "Module",
    "stable_id",
    # Events
    "CircuitOpened",
    "CircuitReset",
    "Event",
    "EventBus",
    "LectureCompleted",
    "LectureFailed",
    "LectureSkipped",
    "LectureStarted",
    "ModuleFinished",
    "ModuleStarted",
    "RetryAttempted",
    "RetryGivenUp",
    "RunFinished",
    "RunStarted",
    # Exceptions
    "BrowserError",
    "BrowserSessionExpiredError",
    "CircuitOpenError",
    "ConfigurationError",
    "CourseAutomationError",
    "LoginRequiredError",
    "PersistenceError",
    "SelectorNotFoundError",
    "VideoError",
    "VideoNotFoundError",
    "VideoStalledError",
    "VideoTimeoutError",
    "WorkflowError",
    # Protocols
    "BrowserSessionProtocol",
    "Clock",
    "LectureRepository",
    "SelectorEngineProtocol",
]
