"""Configuration layer.

Re-exports the ``Settings`` singleton and the selector registry.
"""

from config.selectors import (
    CssStrategy,
    DataAttrStrategy,
    RoleStrategy,
    SelectorIntent,
    SelectorRegistry,
    SelectorStrategy,
    TextStrategy,
    XPathStrategy,
    default_registry,
)
from config.settings import (
    LOGS_DIR,
    PROJECT_ROOT,
    SCREENSHOTS_DIR,
    STATE_BACKUPS_DIR,
    STATE_FILE,
    STORAGE_STATE_FILE,
    Settings,
    get_settings,
)

__all__ = [
    "CssStrategy",
    "DataAttrStrategy",
    "LOGS_DIR",
    "PROJECT_ROOT",
    "RoleStrategy",
    "SCREENSHOTS_DIR",
    "STATE_BACKUPS_DIR",
    "STATE_FILE",
    "STORAGE_STATE_FILE",
    "SelectorIntent",
    "SelectorRegistry",
    "SelectorStrategy",
    "Settings",
    "TextStrategy",
    "XPathStrategy",
    "default_registry",
    "get_settings",
]
