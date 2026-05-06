"""High-level workflows that drive the bot through real tasks."""

from workflows.lecture import LectureWorkflow
from workflows.login import LoginWorkflow
from workflows.navigation import NavigationWorkflow
from workflows.playback import VideoPlaybackWorkflow

__all__ = [
    "LectureWorkflow",
    "LoginWorkflow",
    "NavigationWorkflow",
    "VideoPlaybackWorkflow",
]
