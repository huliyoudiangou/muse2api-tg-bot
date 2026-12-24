"""End-to-end offline test: engine snapshot -> SSE -> MuseClient -> Telegram delivery."""

from __future__ import annotations

import importlib
from pathlib import Path

import httpx
import pytest

from muse2api_bot.chat_service import ChatService
from muse2api_bot.db import Database
from muse2api_bot.muse_client import MuseClient, SnapshotText
from tests.conftest import build_settings
from tests.test_chat_service import FakeBot


async def test_snapshot_stream_delivers_clean_answer_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "vendor" / "muse2api"))
    monkeypatch.setenv("MUSE2API_HOME", str(tmp_path / "muse"))
    monkeypatch.setenv("MUSE2API_PROFILE_ROOT", str(tmp_path / "profile"))
    monkeypatch.setenv("MUSE2API_KEY", "chat-test")
    api = importlib.import_module("app")
    monkeypatch.setattr(api.CFG, "api_key", "chat-test")
    engine_mod = importlib.import_module("engine")

    account = api.store.add_account({"hatch_sess": "offline"}, "offline-chat")
    draft = "早上好。国际新闻若干。\n\n我个人觉得今天最值得盯的是"
    final = "早上好。国际新闻若干。\n\n我个人觉得今天最值得盯的是 AI 芯片管制。"
    sequence = [
        "我来查一下今天的新闻。",
        draft[:30],
        draft,
        engine_mod.ChatSnapshotText("早上好。国际新闻若干。\n\n我个人觉得今天最值得盯的是 AI 芯片管制。"),
    ]

    def fake_stream(*args, **kwargs):
        yield from sequence

    monkeypatch.setattr(api, "safe_chat_stream", fake_stream)
    settings = build_settings(tmp_path)
    db = Database(settings.data_dir / "bot.sqlite3")
    await db.initialize()
    client = MuseClient(settings.muse_api_base, "chat-test", transport=httpx.ASGITransport(app=api.app))
    bot = FakeBot()
    service = ChatService(settings, db, client, bot)
    try:
        ok = await service.run(99, "今日有什么新闻", member_id=7, reply_to_message_id=5)
        assert ok
        history = await db.get_history(99, member_id=7, limit=10)
        assistant = [m["content"] for m in history if m["role"] == "assistant"]
        assert assistant == [final], assistant
        assert bot.edits[-1]["text"] == final
        assert final.count("早上好") == 1
        assert "draft" not in final
        # Direct client check: last emitted item is marked as snapshot replacement.
        items = [c async for c in client.stream_chat([{"role": "user", "content": "x"}], model="muse-spark")]
        assert isinstance(items[-1], SnapshotText) and str(items[-1]) == final
        assert account["id"]
    finally:
        await client.close()
        await db.close()
