from __future__ import annotations

import sqlite3
import time

import pytest

from muse2api_bot.constants import (
    DEFAULT_IMAGE_RATIO,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_SUBMITTING,
)
from muse2api_bot.db import Database


async def test_upgrade_v2_history_is_preserved_without_leaking_to_group_members(tmp_path) -> None:
    path = tmp_path / "bot.sqlite3"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE messages (id INTEGER PRIMARY KEY, chat_id INTEGER, role TEXT, content TEXT, created_at REAL);
        INSERT INTO messages VALUES (1, 123, 'user', 'private', 0), (2, -42, 'user', 'shared', 0);
        PRAGMA user_version=2;
    """)
    old.close()
    for _ in range(2):
        db = Database(path)
        await db.initialize()
        try:
            assert (await db.get_history(123, limit=1))[0]["content"] == "private"
            assert await db.get_history(-42, limit=1, member_id=123) == []
            assert (await db.get_history(-42, limit=1))[0]["content"] == "shared"
        finally:
            await db.close()


async def test_v3_settings_and_messages_migrate_to_v4(tmp_path) -> None:
    path = tmp_path / "v3.sqlite3"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE chat_settings (
            chat_id INTEGER PRIMARY KEY,
            image_ratio TEXT NOT NULL, video_ratio TEXT NOT NULL,
            video_duration INTEGER NOT NULL, video_mode TEXT NOT NULL,
            system_prompt TEXT NOT NULL, updated_at REAL NOT NULL
        );
        INSERT INTO chat_settings VALUES (-100, '16:9', '9:16', 10, 'edit', '设定', 123.0);
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL,
            member_id INTEGER NOT NULL DEFAULT 0, role TEXT NOT NULL, content TEXT NOT NULL, created_at REAL NOT NULL
        );
        INSERT INTO messages (chat_id, member_id, role, content, created_at) VALUES (-100, 7, 'user', '旧问题', 1);
        PRAGMA user_version=3;
    """)
    old.close()
    db = Database(path)
    await db.initialize()
    try:
        s = await db.get_chat_settings(-100)
        assert s.image_ratio == "16:9" and s.video_duration == 10 and s.system_prompt == "设定"
        assert (await db.get_history(-100, member_id=7, limit=5))[0]["content"] == "旧问题"
        # A new topic starts clean and can have independent settings.
        assert await db.get_history(-100, member_id=7, thread_id=555, limit=5) == []
        s2 = await db.update_chat_settings(-100, thread_id=555, image_ratio="1:1")
        assert s2.image_ratio == "1:1"
        assert (await db.get_chat_settings(-100)).image_ratio == "16:9"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_chat_settings_and_history(tmp_path) -> None:
    db = Database(tmp_path / "bot.sqlite3")
    await db.initialize()
    try:
        chat = await db.get_chat_settings(42)
        assert chat.image_ratio == DEFAULT_IMAGE_RATIO
        updated = await db.update_chat_settings(
            42,
            image_ratio="9:16",
            video_duration=10,
            video_mode="extend",
        )
        assert updated.image_ratio == "9:16"
        assert updated.video_duration == 10
        assert updated.video_mode == "extend"

        with pytest.raises(ValueError):
            await db.update_chat_settings(42, image_ratio="21:9")
        with pytest.raises(ValueError):
            await db.update_chat_settings(42, video_duration=31)
        with pytest.raises(ValueError):
            await db.update_chat_settings(42, unknown="x")

        for index in range(6):
            await db.add_message(42, "user", f"u{index}", max_messages=4)
            await db.add_message(42, "assistant", f"a{index}", max_messages=4)
        history = await db.get_history(42, limit=10)
        assert len(history) == 4
        assert history[-1]["content"] == "a5"
        assert history[0]["content"] == "u4"
        await db.clear_history(42)
        assert await db.get_history(42, limit=10) == []
    finally:
        await db.close()


def _job(job_id: str, *, kind: str = "image", status: str = JOB_STATUS_QUEUED, chat_id: int = 100) -> dict:
    now = time.time()
    return {
        "id": job_id,
        "user_id": 7,
        "chat_id": chat_id,
        "kind": kind,
        "status": status,
        "prompt": "cat",
        "params": {"model": "muse-image-2.0", "aspect_ratio": "1:1"},
        "refs": [{"kind": "image", "path": "refs/x/001.jpg"}],
        "idempotency_key": "key-1" if kind == "image" else None,
        "created_at": now,
        "updated_at": now,
    }


@pytest.mark.asyncio
async def test_cookie_import_records(tmp_path) -> None:
    db = Database(tmp_path / "bot.sqlite3")
    await db.initialize()
    try:
        assert await db.get_cookie_import("folder", "main") is None
        await db.upsert_cookie_import(
            source="folder",
            label="main",
            account_id="acc1",
            cookie_hash="hash1",
        )
        record = await db.get_cookie_import("folder", "main")
        assert record is not None
        assert record["account_id"] == "acc1"
        assert record["cookie_hash"] == "hash1"

        await db.upsert_cookie_import(
            source="folder",
            label="main",
            account_id="acc2",
            cookie_hash="hash2",
        )
        record = await db.get_cookie_import("folder", "main")
        assert record is not None
        assert record["account_id"] == "acc2"
        assert record["cookie_hash"] == "hash2"

        records = await db.list_cookie_imports()
        assert len(records) == 1
        assert records[0]["label"] == "main"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_job_lifecycle(tmp_path) -> None:
    db = Database(tmp_path / "bot.sqlite3")
    await db.initialize()
    try:
        job = await db.create_job(_job("img_1"))
        assert job["status"] == JOB_STATUS_QUEUED
        assert job["refs"][0]["path"] == "refs/x/001.jpg"
        assert await db.count_active_for_user(7) == 1
        assert await db.count_active_total() == 1

        assert await db.claim_queued_job("img_1") is True
        assert await db.claim_queued_job("img_1") is False
        claimed = await db.get_job("img_1")
        assert claimed["status"] == JOB_STATUS_SUBMITTING
        assert claimed["attempts"] == 1

        await db.update_job(
            "img_1",
            status=JOB_STATUS_COMPLETED,
            delivered=True,
            finished_at=time.time(),
            result_url="/v1/media/x.webp",
        )
        done = await db.get_job("img_1")
        assert done["delivered"] is True
        assert await db.count_active_for_user(7) == 0
        assert await db.count_by_status() == {JOB_STATUS_COMPLETED: 1}
        assert await db.list_resumable_jobs() == []

        await db.update_job("img_1", finished_at=time.time() - 86400 * 10)
        assert len(await db.list_finished_jobs_before(time.time())) == 1
        assert await db.cleanup_finished_jobs(time.time()) == 1
        assert await db.get_job("img_1") is None
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_jobs_are_scoped_by_chat(tmp_path) -> None:
    db = Database(tmp_path / "bot.sqlite3")
    await db.initialize()
    try:
        await db.create_job(_job("img_a", chat_id=100))
        await db.create_job(_job("img_b", chat_id=200))
        assert [job["id"] for job in await db.list_recent_jobs(100, limit=10)] == ["img_a"]
        assert [job["id"] for job in await db.list_recent_jobs(200, limit=10)] == ["img_b"]
    finally:
        await db.close()
