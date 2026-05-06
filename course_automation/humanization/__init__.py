"""Humanization helpers: realistic delays, mouse movement, idle-defeating watchdog."""

from humanization.delays import (
    jittered_sleep,
    long_pause,
    medium_pause,
    short_pause,
)
from humanization.keepalive import KeepAliveWatchdog
from humanization.pointer import (
    hover_and_click,
    move_mouse_naturally,
    random_scroll,
)

__all__ = [
    "KeepAliveWatchdog",
    "hover_and_click",
    "jittered_sleep",
    "long_pause",
    "medium_pause",
    "move_mouse_naturally",
    "random_scroll",
    "short_pause",
]
