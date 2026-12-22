"""Small typed domain objects shared by storage and handlers."""

from __future__ import annotations

from dataclasses import dataclass

from .constants import (
    DEFAULT_IMAGE_RATIO,
    DEFAULT_SYSTEM_PROMPT,
    DEFAULT_VIDEO_DURATION,
    DEFAULT_VIDEO_MODE,
    DEFAULT_VIDEO_RATIO,
)


@dataclass(slots=True)
class ChatSettings:
    chat_id: int
    image_ratio: str = DEFAULT_IMAGE_RATIO
    video_ratio: str = DEFAULT_VIDEO_RATIO
    video_duration: int = DEFAULT_VIDEO_DURATION
    video_mode: str = DEFAULT_VIDEO_MODE
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    updated_at: float = 0.0
