from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from muse2api_bot.config import Settings  # noqa: E402


def build_settings(tmp_path: Path, **overrides: str) -> Settings:
    env = {
        "TELEGRAM_BOT_TOKEN": "123456:TEST-TOKEN",
        "MUSE_API_BASE": "https://muse.example.com/v1",
        "MUSE_API_KEY": "m2a_test_secret",
        "BOT_DATA_DIR": str(tmp_path / "data"),
        "MAX_HISTORY_MESSAGES": "40",
        "MAX_ACTIVE_JOBS_PER_USER": "2",
        "MAX_INFLIGHT_JOBS": "4",
        "MAX_TOTAL_ACTIVE_JOBS": "20",
        "IMAGE_POLL_INTERVAL_SECONDS": "1",
        "VIDEO_POLL_INTERVAL_SECONDS": "1",
        "STATUS_EDIT_INTERVAL_SECONDS": "2",
        "IMAGE_JOB_TIMEOUT_SECONDS": "60",
        "VIDEO_JOB_TIMEOUT_SECONDS": "60",
    }
    env.update(overrides)
    return Settings.from_env(env)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return build_settings(tmp_path)
