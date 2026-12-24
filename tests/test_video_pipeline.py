"""Exercise the bundled API, worker, polling and Telegram upload without live accounts."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from muse2api_bot.db import Database
from muse2api_bot.jobs import JobManager
from muse2api_bot.muse_client import MuseClient
from tests.conftest import build_settings
from tests.test_jobs import FakeBot, wait_for_status


async def test_delayed_video_reaches_telegram_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi", reason="install vendor/muse2api/requirements.txt to test the bundled API")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "vendor" / "muse2api"))
    monkeypatch.setenv("MUSE2API_HOME", str(tmp_path / "muse"))
    monkeypatch.setenv("MUSE2API_PROFILE_ROOT", str(tmp_path / "profile"))
    monkeypatch.setenv("MUSE2API_KEY", "offline-only")
    monkeypatch.setenv("MUSE2API_VIDEO_TIMEOUT", "600")
    api = importlib.import_module("app")
    monkeypatch.setattr(api.CFG, "api_key", "offline-only")
    engine = api.engine
    now = 0.0
    release = threading.Event()
    prompts = []
    clip = b"\x00\x00\x00\x18ftypisom" + b"test video payload"
    notice = "收到，16:9 横屏、6 秒，小猫钓鱼 — 直接生成。"

    def advance(seconds):
        nonlocal now
        now += seconds
        if now >= 30:
            assert release.wait(5), "Bot never polled the pending task"

    def attachments():
        if now < 300:
            return []
        if now < 480:
            return [{"tid": "presentation-video", "src": "poster.jpg", "w": 1280, "h": 720}]
        return [{"tid": "presentation-video", "src": "blob:clip", "vSrc": "blob:clip", "w": 1280, "h": 720}]

    def extract(src, *, expect):
        assert src == "blob:clip" and expect == "video"
        return clip, "video/mp4", src

    def generation(prompt, kind, timeout, *, on_acquired, on_progress, **kwargs):
        on_acquired()
        engine.page = SimpleNamespace(js=lambda _: json.dumps({"cnt": 1, "txt": notice, "path": "/thread/1"}))
        return engine._generate_attached(prompt, kind, now + timeout, on_progress, None, set()), "offline"

    clock = SimpleNamespace(time=lambda: now, monotonic=lambda: now, sleep=advance)
    monkeypatch.setattr(sys.modules[engine.__class__.__module__], "time", clock)
    monkeypatch.setattr(engine, "_scroll_bottom", lambda: None)
    monkeypatch.setattr(engine, "_agent_count", lambda: 0)
    monkeypatch.setattr(engine, "_click_builtin_option", lambda: "")
    monkeypatch.setattr(engine, "_send", lambda prompt: prompts.append(prompt) or "clicked")
    monkeypatch.setattr(engine, "attachments", attachments)
    monkeypatch.setattr(engine, "extract_bytes", extract)
    monkeypatch.setattr(api, "_run_generation", generation)

    class UploadBot(FakeBot):
        async def send_video(self, **kwargs):
            assert Path(kwargs["video"].path).read_bytes() == clip
            return await super().send_video(**kwargs)

    bot = UploadBot()
    settings = build_settings(tmp_path)
    db = Database(settings.data_dir / "bot.sqlite3")
    await db.initialize()
    client = MuseClient(settings.muse_api_base, "offline-only", transport=httpx.ASGITransport(app=api.app))
    polls = []

    async def on_poll(_seconds):
        polls.append(now)
        if now >= 30:
            release.set()
        await asyncio.sleep(0.005)

    manager = JobManager(settings, db, client, bot, sleep=on_poll)
    await manager.start()
    try:
        job = await manager.enqueue(user_id=7, chat_id=8, kind="video", prompt="帮我生成一个小猫钓鱼的视频.", params={})
        done = await wait_for_status(db, job["id"], {"completed", "failed"}, timeout=8)
        assert done["status"] == "completed", done["error"]
        assert polls and now >= 480 and done["delivered"]
        assert len(prompts) == len(bot.sent_videos) == 1
        assert bot.sent_videos[0]["chat_id"] == 8
        assert not bot.sent_photos and not bot.sent_documents
    finally:
        release.set()
        await manager.stop()
        await client.close()
        await db.close()
