from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest

from muse2api_bot.db import Database
from muse2api_bot.jobs import JobLimitError, JobManager
from muse2api_bot.muse_client import MuseClient
from tests.conftest import build_settings


class FakeBot:
    def __init__(self) -> None:
        self.edits: list[dict] = []
        self.deleted: list[dict] = []
        self.sent_messages: list[dict] = []
        self.sent_photos: list[dict] = []
        self.sent_documents: list[dict] = []
        self.sent_videos: list[dict] = []

    async def edit_message_text(self, **kwargs):
        self.edits.append(kwargs)
        return True

    async def delete_message(self, **kwargs):
        self.deleted.append(kwargs)
        return True

    async def send_message(self, **kwargs):
        self.sent_messages.append(kwargs)
        return True

    async def send_photo(self, **kwargs):
        self.sent_photos.append(kwargs)
        return True

    async def send_document(self, **kwargs):
        self.sent_documents.append(kwargs)
        return True

    async def send_video(self, **kwargs):
        self.sent_videos.append(kwargs)
        return True

    async def send_chat_action(self, **kwargs):
        return True


async def no_sleep(_seconds: float) -> None:
    return None


async def wait_for_status(db: Database, job_id: str, statuses: set[str], timeout: float = 3.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        job = await db.get_job(job_id)
        if job and job["status"] in statuses:
            return job
        await asyncio.sleep(0.01)
    raise AssertionError(f"job {job_id} did not reach {statuses}")


async def wait_until(predicate, timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not reached in time")


def image_api(calls: list[httpx.Request], *, task_id: str = "task_img_1") -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/v1/images/tasks" and request.method == "POST":
            payload = json.loads(request.content)
            assert payload["prompt"].startswith("一只猫")
            assert "不要生成多个候选" in payload["prompt"]
            assert request.headers["Idempotency-Key"]
            return httpx.Response(202, json={"id": task_id, "status": "queued"})
        if request.url.path == f"/v1/images/tasks/{task_id}":
            return httpx.Response(
                200,
                json={
                    "id": task_id,
                    "status": "completed",
                    "progress": 100,
                    "data": [{"url": f"/v1/media/{task_id}.webp"}],
                },
            )
        if request.url.path == f"/v1/media/{task_id}.webp":
            return httpx.Response(
                200,
                content=b"fake-webp",
                headers={"content-type": "image/webp"},
            )
        return httpx.Response(404, json={"detail": "unexpected request"})

    return httpx.MockTransport(handler)


def video_api(calls: list[httpx.Request], *, task_id: str = "task_vid_1") -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/v1/videos" and request.method == "POST":
            payload = json.loads(request.content)
            assert payload["prompt"] == "海浪"
            assert payload["duration"] == 10
            return httpx.Response(200, json={"id": task_id, "status": "queued"})
        if request.url.path == f"/v1/videos/{task_id}":
            return httpx.Response(
                200,
                json={"id": task_id, "status": "completed", "result": {"url": f"/v1/media/{task_id}.mp4"}},
            )
        if request.url.path == f"/v1/videos/{task_id}/content":
            return httpx.Response(
                200,
                content=b"fake-mp4",
                headers={"content-type": "video/mp4"},
            )
        return httpx.Response(404, json={"detail": "unexpected request"})

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_image_job_end_to_end(tmp_path: Path) -> None:
    settings = build_settings(tmp_path, MAX_INFLIGHT_JOBS="1")
    db = Database(settings.data_dir / "bot.sqlite3")
    await db.initialize()
    calls: list[httpx.Request] = []
    client = MuseClient(
        settings.muse_api_base,
        "key",
        transport=image_api(calls),
        retry_backoff_seconds=0,
    )
    bot = FakeBot()
    manager = JobManager(settings, db, client, bot, sleep=no_sleep)
    await manager.start()
    try:
        job = await manager.enqueue(
            user_id=7,
            chat_id=8,
            kind="image",
            prompt="一只猫",
            params={"model": "muse-image-2.0", "aspect_ratio": "1:1"},
            status_message_id=123,
        )
        done = await wait_for_status(db, job["id"], {"completed", "failed"})
        assert done["status"] == "completed"
        assert done["delivered"] is True
        assert done["result_url"] == "/v1/media/task_img_1.webp"
        assert done["remote_id"] == "task_img_1"
        assert bot.sent_photos, "image result must be delivered via sendPhoto"
        await wait_until(lambda: bool(bot.deleted), timeout=2.0)
        assert any(call.url.path == "/v1/images/tasks" for call in calls)
        assert any(call.url.path.endswith("/task_img_1.webp") for call in calls)
        assert all(call.headers["Authorization"] == "Bearer key" for call in calls)
    finally:
        await manager.stop()
        await client.close()
        await db.close()


@pytest.mark.asyncio
async def test_video_job_end_to_end(tmp_path: Path) -> None:
    settings = build_settings(tmp_path)
    db = Database(settings.data_dir / "bot.sqlite3")
    await db.initialize()
    calls: list[httpx.Request] = []
    client = MuseClient(
        settings.muse_api_base,
        "key",
        transport=video_api(calls),
        retry_backoff_seconds=0,
    )
    bot = FakeBot()
    manager = JobManager(settings, db, client, bot, sleep=no_sleep)
    await manager.start()
    try:
        job = await manager.enqueue(
            user_id=7,
            chat_id=8,
            kind="video",
            prompt="海浪",
            params={
                "model": "muse-video-2.0",
                "aspect_ratio": "9:16",
                "duration": 10,
            },
            status_message_id=456,
        )
        done = await wait_for_status(db, job["id"], {"completed", "failed"})
        assert done["status"] == "completed"
        assert done["delivered"] is True
        assert bot.sent_videos, "video result must be delivered via sendVideo"
        assert bot.sent_videos[0]["chat_id"] == 8
        assert not bot.sent_documents
        assert any(call.url.path == "/v1/videos/task_vid_1/content" for call in calls)
    finally:
        await manager.stop()
        await client.close()
        await db.close()


@pytest.mark.asyncio
async def test_interrupted_idempotent_image_is_requeued(tmp_path: Path) -> None:
    settings = build_settings(tmp_path)
    db = Database(settings.data_dir / "bot.sqlite3")
    await db.initialize()
    now = time.time()
    await db.create_job(
        {
            "id": "img_resume",
            "user_id": 1,
            "chat_id": 2,
            "kind": "image",
            "status": "submitting",
            "prompt": "一只猫",
            "params": {"model": "muse-image-2.0", "aspect_ratio": "1:1"},
            "idempotency_key": "muse-tg-img_resume",
            "status_message_id": 11,
            "created_at": now,
            "updated_at": now,
        }
    )
    calls: list[httpx.Request] = []
    client = MuseClient(
        settings.muse_api_base,
        "key",
        transport=image_api(calls),
        retry_backoff_seconds=0,
    )
    bot = FakeBot()
    manager = JobManager(settings, db, client, bot, sleep=no_sleep)
    await manager.start()
    try:
        done = await wait_for_status(db, "img_resume", {"completed", "failed"})
        assert done["status"] == "completed"
        assert any(call.headers["Idempotency-Key"] == "muse-tg-img_resume" for call in calls)
    finally:
        await manager.stop()
        await client.close()
        await db.close()


@pytest.mark.asyncio
async def test_interrupted_video_submission_is_not_retried(tmp_path: Path) -> None:
    settings = build_settings(tmp_path)
    db = Database(settings.data_dir / "bot.sqlite3")
    await db.initialize()
    now = time.time()
    await db.create_job(
        {
            "id": "vid_resume",
            "user_id": 1,
            "chat_id": 2,
            "kind": "video",
            "status": "submitting",
            "prompt": "海浪",
            "params": {"model": "muse-video-2.0", "aspect_ratio": "16:9", "duration": 10},
            "status_message_id": 11,
            "created_at": now,
            "updated_at": now,
        }
    )
    calls: list[httpx.Request] = []
    client = MuseClient(
        settings.muse_api_base,
        "key",
        transport=video_api(calls),
        retry_backoff_seconds=0,
    )
    bot = FakeBot()
    manager = JobManager(settings, db, client, bot, sleep=no_sleep)
    await manager.start()
    try:
        job = await db.get_job("vid_resume")
        assert job is not None and job["status"] == "failed"
        assert "避免重复消耗额度" in job["error"]
        assert not calls, "an ambiguous video submission must not be auto-retried"
        assert bot.edits
    finally:
        await manager.stop()
        await client.close()
        await db.close()


@pytest.mark.asyncio
async def test_user_job_limit(tmp_path: Path) -> None:
    settings = build_settings(tmp_path, MAX_ACTIVE_JOBS_PER_USER="1")
    db = Database(settings.data_dir / "bot.sqlite3")
    await db.initialize()
    client = MuseClient(settings.muse_api_base, "key", transport=image_api([]))
    bot = FakeBot()
    manager = JobManager(settings, db, client, bot, sleep=no_sleep)
    try:
        await manager.enqueue(
            user_id=7,
            chat_id=8,
            kind="image",
            prompt="一只猫",
            params={"model": "muse-image-2.0", "aspect_ratio": "1:1"},
        )
        with pytest.raises(JobLimitError):
            await manager.enqueue(
                user_id=7,
                chat_id=8,
                kind="image",
                prompt="另一只猫",
                params={"model": "muse-image-2.0", "aspect_ratio": "1:1"},
            )
    finally:
        await manager.stop()
        await client.close()
        await db.close()


@pytest.mark.asyncio
async def test_transient_image_submit_error_is_requeued(tmp_path: Path) -> None:
    settings = build_settings(tmp_path)
    db = Database(settings.data_dir / "bot.sqlite3")
    await db.initialize()
    attempts = 0
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        calls.append(request)
        if request.url.path == "/v1/images/tasks" and request.method == "POST":
            attempts += 1
            # The client retries four times internally per claim.  Fail the
            # first claim completely, then succeed so the manager's idempotent
            # requeue can be observed.
            if attempts <= 4:
                return httpx.Response(503, json={"detail": "overloaded"})
            return httpx.Response(202, json={"id": "task_retry", "status": "queued"})
        if request.url.path == "/v1/images/tasks/task_retry":
            return httpx.Response(
                200,
                json={
                    "id": "task_retry",
                    "status": "completed",
                    "data": [{"url": "/v1/media/task_retry.webp"}],
                },
            )
        if request.url.path == "/v1/media/task_retry.webp":
            return httpx.Response(200, content=b"webp", headers={"content-type": "image/webp"})
        return httpx.Response(404, json={"detail": "missing"})

    client = MuseClient(
        settings.muse_api_base,
        "key",
        transport=httpx.MockTransport(handler),
        retry_backoff_seconds=0,
    )
    bot = FakeBot()
    manager = JobManager(settings, db, client, bot, sleep=no_sleep)
    await manager.start()
    try:
        job = await manager.enqueue(
            user_id=7,
            chat_id=8,
            kind="image",
            prompt="一只猫",
            params={"model": "muse-image-2.0", "aspect_ratio": "1:1"},
            status_message_id=321,
        )
        done = await wait_for_status(db, job["id"], {"completed", "failed"})
        assert done["status"] == "completed", done
        assert done["attempts"] == 2
        headers = [call.headers["Idempotency-Key"] for call in calls if call.method == "POST"]
        assert headers and len(set(headers)) == 1
    finally:
        await manager.stop()
        await client.close()
        await db.close()


@pytest.mark.asyncio
async def test_delivery_falls_back_to_document_for_large_video(tmp_path: Path) -> None:
    settings = build_settings(tmp_path, MAX_UPLOAD_MB="1")
    db = Database(settings.data_dir / "bot.sqlite3")
    await db.initialize()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/videos":
            return httpx.Response(200, json={"id": "task_big", "status": "queued"})
        if request.url.path == "/v1/videos/task_big":
            return httpx.Response(
                200,
                json={
                    "id": "task_big",
                    "status": "completed",
                    "result": {"url": "/v1/media/task_big.mp4"},
                },
            )
        if request.url.path == "/v1/videos/task_big/content":
            return httpx.Response(
                200,
                content=b"x" * 2048,
                headers={"content-type": "video/mp4"},
            )
        return httpx.Response(404, json={"detail": "missing"})

    client = MuseClient(
        settings.muse_api_base,
        "key",
        transport=httpx.MockTransport(handler),
        retry_backoff_seconds=0,
    )

    class RejectingBot(FakeBot):
        async def send_video(self, **kwargs):
            from aiogram.exceptions import TelegramBadRequest

            raise TelegramBadRequest(method=None, message="Bad Request: wrong file identifier")

    bot = RejectingBot()
    manager = JobManager(settings, db, client, bot, sleep=no_sleep)
    await manager.start()
    try:
        job = await manager.enqueue(
            user_id=7,
            chat_id=8,
            kind="video",
            prompt="海浪",
            params={"model": "muse-video-2.0", "aspect_ratio": "16:9", "duration": 6},
            status_message_id=777,
        )
        done = await wait_for_status(db, job["id"], {"completed", "failed"})
        assert done["status"] == "completed"
        assert done["delivered"] is True
        assert bot.sent_documents, "a rejected sendVideo must fall back to a document"
    finally:
        await manager.stop()
        await client.close()
        await db.close()


@pytest.mark.asyncio
async def test_oversized_media_is_reported_with_public_link(tmp_path: Path) -> None:
    settings = build_settings(tmp_path, MAX_UPLOAD_MB="1", MUSE_PUBLIC_BASE="https://cdn.example.com")
    db = Database(settings.data_dir / "bot.sqlite3")
    await db.initialize()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/videos":
            return httpx.Response(200, json={"id": "task_huge", "status": "queued"})
        if request.url.path == "/v1/videos/task_huge":
            return httpx.Response(
                200,
                json={
                    "id": "task_huge",
                    "status": "completed",
                    "result": {"url": "/v1/media/task_huge.mp4"},
                },
            )
        if request.url.path == "/v1/videos/task_huge/content":
            return httpx.Response(
                200,
                content=b"x" * (2 * 1024 * 1024),
                headers={"content-type": "video/mp4", "content-length": str(2 * 1024 * 1024)},
            )
        return httpx.Response(404, json={"detail": "missing"})

    client = MuseClient(
        settings.muse_api_base,
        "key",
        transport=httpx.MockTransport(handler),
        retry_backoff_seconds=0,
    )
    bot = FakeBot()
    manager = JobManager(settings, db, client, bot, sleep=no_sleep)
    await manager.start()
    try:
        job = await manager.enqueue(
            user_id=7,
            chat_id=8,
            kind="video",
            prompt="海浪",
            params={"model": "muse-video-2.0", "aspect_ratio": "16:9", "duration": 6},
            status_message_id=888,
        )
        done = await wait_for_status(db, job["id"], {"completed", "failed"})
        assert done["status"] == "completed"
        assert done["delivered"] is False
        assert not bot.sent_videos
        await wait_until(
            lambda: any("https://cdn.example.com/v1/media/task_huge.mp4" in str(edit["text"]) for edit in bot.edits),
            timeout=2.0,
        )
    finally:
        await manager.stop()
        await client.close()
        await db.close()


@pytest.mark.asyncio
async def test_remote_failure_is_reported(tmp_path: Path) -> None:
    settings = build_settings(tmp_path)
    db = Database(settings.data_dir / "bot.sqlite3")
    await db.initialize()
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/v1/images/tasks":
            return httpx.Response(202, json={"id": "task_fail", "status": "queued"})
        if request.url.path == "/v1/images/tasks/task_fail":
            return httpx.Response(200, json={"id": "task_fail", "status": "failed", "error": "额度不足"})
        return httpx.Response(404, json={"detail": "missing"})

    client = MuseClient(
        settings.muse_api_base,
        "key",
        transport=httpx.MockTransport(handler),
        retry_backoff_seconds=0,
    )
    bot = FakeBot()
    manager = JobManager(settings, db, client, bot, sleep=no_sleep)
    await manager.start()
    try:
        job = await manager.enqueue(
            user_id=7,
            chat_id=8,
            kind="image",
            prompt="一只猫",
            params={"model": "muse-image-2.0", "aspect_ratio": "1:1"},
            status_message_id=999,
        )
        failed = await wait_for_status(db, job["id"], {"failed", "completed"})
        assert failed["status"] == "failed"
        assert "额度不足" in failed["error"]
        await wait_until(
            lambda: any("额度不足" in str(edit["text"]) for edit in bot.edits),
            timeout=2.0,
        )
        assert not bot.sent_photos
    finally:
        await manager.stop()
        await client.close()
        await db.close()
