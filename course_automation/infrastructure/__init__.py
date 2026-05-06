"""Infrastructure layer.

Contains adapters between the core/middleware layers and the outside
world (Playwright, the filesystem, stdlib logging).
"""

from infrastructure.browser import BrowserSession
from infrastructure.logging_setup import (
    ContextLogger,
    configure_logging,
    get_logger,
)
from infrastructure.persistence import (
    JsonLectureRepository,
    Migration,
    MigrationRegistry,
    RecoveryService,
)
from infrastructure.selector_engine import SelectorEngine

__all__ = [
    "BrowserSession",
    "ContextLogger",
    "JsonLectureRepository",
    "Migration",
    "MigrationRegistry",
    "RecoveryService",
    "SelectorEngine",
    "configure_logging",
    "get_logger",
]
