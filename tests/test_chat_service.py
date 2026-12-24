from __future__ import annotations

import asyncio
from pathlib import Path

from muse2api_bot.chat_service import ChatService
from muse2api_bot.db import Database
from muse2api_bot.jobs import JobManager
from tests.conftest import build_settings


class FakeMessage:
    def __init__(self, bot: FakeBot, message_id: int, chat_id: int) -> None:
        self.bot = bot
        self.message_id = message_id
        self.chat_id = chat_id

    @property
    def chat(self) -> object:
        return type("Chat", (), {"id": self.chat_id})()

    async def edit_text(self, text: str, **kwargs: object) -> bool:
        self.bot.edits.append({"message_id": self.message_id, "text": text})
        return True

    async def delete(self) -> bool:
        self.bot.deleted.append(self.message_id)
        return True


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []
        self.edits: list[dict[str, object]] = []
        self.deleted: list[int] = []
        self._next_id = 100

    async def send_message(self, **kwargs: object) -> FakeMessage:
        self.sent.append(kwargs)
        message = FakeMessage(self, self._next_id, int(kwargs["chat_id"]))
        self._next_id += 1
        return message

    async def send_chat_action(self, **kwargs: object) -> bool:
        return True

    async def edit_message_text(self, **kwargs: object) -> bool:
        self.edits.append(kwargs)
        return True


class SlowClient:
    """Streams one short answer after a delay so overlap is observable."""

    def __init__(self, delay: float = 0.2) -> None:
        self.delay = delay
        self.gate: asyncio.Event | None = None
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self.received: list[list[dict]] = []

    async def stream_chat(self, messages, *, model=None, timeout=300.0):  # noqa: ANN001, ANN201
        self.calls += 1
        self.received.append(list(messages))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.gate is not None:
                await self.gate.wait()
            else:
                await asyncio.sleep(self.delay)
            yield "答"
            yield "案"
        finally:
            self.active -= 1


async def wait_until(predicate, timeout: float = 3.0) -> None:  # noqa: ANN001
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("condition was not reached in time")


async def make_service(tmp_path: Path, **overrides: str) -> tuple[ChatService, Database, FakeBot, SlowClient]:
    settings = build_settings(tmp_path, **overrides)
    db = Database(settings.data_dir / "bot.sqlite3")
    await db.initialize()
    bot = FakeBot()
    client = SlowClient()
    return ChatService(settings, db, client, bot), db, bot, client  # type: ignore[arg-type]


async def test_chat_concurrency_cap_rejects_extra_questions(tmp_path: Path) -> None:
    service, db, bot, client = await make_service(
        tmp_path,
        MAX_CONCURRENT_TASKS="1",
        CHAT_QUEUE_TIMEOUT_SECONDS="0",
    )
    try:
        first = asyncio.create_task(service.run(1, "问题一"))
        await wait_until(lambda: client.active == 1)

        accepted = await service.run(2, "问题二")

        assert accepted is False
        texts = [str(message.get("text")) for message in bot.sent]
        texts += [str(edit.get("text")) for edit in bot.edits]
        assert any("已达上限" in text for text in texts)
        assert not any("已排队" in text for text in texts)
        assert await first is True
        assert client.calls == 1
    finally:
        await db.close()


async def test_chat_concurrency_allows_two_parallel_turns(tmp_path: Path) -> None:
    service, db, _bot, client = await make_service(
        tmp_path,
        MAX_CONCURRENT_TASKS="2",
    )
    try:
        results = await asyncio.gather(
            service.run(1, "问题一"),
            service.run(2, "问题二"),
        )
        assert results == [True, True]
        assert client.max_active == 2
    finally:
        await db.close()


async def test_group_members_can_overlap_and_do_not_share_context(tmp_path: Path) -> None:
    service, db, bot, client = await make_service(tmp_path)
    try:
        results = await asyncio.gather(
            service.run(-100, "一号的问题", member_id=1, reply_to_message_id=41),
            service.run(-100, "二号的问题", member_id=2, reply_to_message_id=42),
        )
        assert results == [True, True]
        assert client.max_active == 2
        assert {m["reply_to_message_id"] for m in bot.sent} == {41, 42}
        assert (await db.get_history(-100, member_id=1, limit=10))[0]["content"] == "一号的问题"
        assert (await db.get_history(-100, member_id=2, limit=10))[0]["content"] == "二号的问题"
        assert await db.get_history(-100, limit=10) == []
        assert await db.clear_history(-100) == 4
    finally:
        await db.close()


async def test_media_and_group_chat_share_two_slots(tmp_path: Path) -> None:
    service, db, bot, client = await make_service(tmp_path, CHAT_QUEUE_TIMEOUT_SECONDS="5")
    manager = JobManager(service.settings, db, client, bot, limiter=service.limiter)
    release = asyncio.Event()
    started = asyncio.Event()

    async def hold_video(job_id: str) -> None:
        started.set()
        await release.wait()
        await db.update_job(job_id, status="completed")

    client.gate = asyncio.Event()
    manager._run_job = hold_video
    await manager.start()
    try:
        await manager.enqueue(user_id=9, chat_id=-100, kind="video", prompt="猫", params={})
        await asyncio.wait_for(started.wait(), 2)
        first = asyncio.create_task(service.run(-100, "问题一", member_id=1))
        await wait_until(lambda: client.active == 1)
        second = asyncio.create_task(service.run(-100, "问题二", member_id=2))
        await wait_until(lambda: service.limiter.waiting == 1)
        assert service.limiter.active == 2 and client.calls == 1
        assert not await service.run(-100, "重复的问题", member_id=2)
        client.gate.set()
        assert await asyncio.gather(first, second) == [True, True]
        assert client.max_active == 1 and client.calls == 2
        assert any("已排队" in str(m["text"]) for m in bot.sent)
        assert bot.deleted
    finally:
        release.set()
        await manager.stop()
        await db.close()
    assert service.limiter.active == 0


async def test_unsent_video_stays_queued_across_shutdown(tmp_path: Path) -> None:
    service, db, bot, client = await make_service(tmp_path, MAX_CONCURRENT_TASKS="1")
    manager = JobManager(service.settings, db, client, bot, limiter=service.limiter)
    try:
        async with service.limiter.slot():
            await manager.start()
            job = await manager.enqueue(user_id=1, chat_id=-100, kind="video", prompt="猫", params={})
            await wait_until(lambda: service.limiter.waiting == 1)
            await manager.stop()
            assert service.limiter.waiting == 0
            row = await db.get_job(job["id"])
            assert row["status"] == "queued" and row["attempts"] == 0
    finally:
        await manager.stop()
        await db.close()


async def test_timeout_keeps_visible_retry_message(tmp_path: Path) -> None:
    service, db, bot, client = await make_service(tmp_path, MAX_CONCURRENT_TASKS="1", CHAT_QUEUE_TIMEOUT_SECONDS="1")
    try:
        async with service.limiter.slot():
            assert not await service.run(-100, "问题", member_id=7)
        assert "已排队" in bot.sent[0]["text"]
        assert "稍后再问" in bot.edits[-1]["text"]
        assert not bot.deleted and client.calls == 0
        assert await service.run(-100, "重试", member_id=7)
    finally:
        await db.close()


async def test_standalone_ask_has_no_history_and_does_not_pollute(tmp_path: Path) -> None:
    service, db, _bot, client = await make_service(tmp_path)
    try:
        assert await service.run(-100, "第一问", member_id=1, thread_id=55)
        history_after_first = await db.get_history(-100, member_id=1, thread_id=55, limit=10)
        assert len(history_after_first) == 2

        assert await service.run(-100, "独立提问", member_id=1, thread_id=55, standalone=True)
        sent = client.received[-1]
        assert sent == [{"role": "user", "content": "独立提问"}], sent
        assert (await db.get_history(-100, member_id=1, thread_id=55, limit=10)) == history_after_first
    finally:
        await db.close()


async def test_forum_topics_have_isolated_history_and_pending_state(tmp_path: Path) -> None:
    service, db, _bot, client = await make_service(tmp_path)
    try:
        await asyncio.gather(
            service.run(-100, "话题A的问题", member_id=1, thread_id=101),
            service.run(-100, "话题B的问题", member_id=1, thread_id=102),
        )
        # Concurrent turns in different topics of the same group overlap.
        assert client.max_active == 2
        a = await db.get_history(-100, member_id=1, thread_id=101, limit=10)
        b = await db.get_history(-100, member_id=1, thread_id=102, limit=10)
        assert [m["content"] for m in a] == ["话题A的问题", "答案"], a
        assert [m["content"] for m in b] == ["话题B的问题", "答案"], b
        # Follow-up in topic A includes only topic A history.
        await service.run(-100, "话题A的追问", member_id=1, thread_id=101)
        follow_up = client.received[-1]
        assert "话题B的问题" not in str(follow_up) and "话题A的问题" in str(follow_up), follow_up
        assert await db.get_history(-100, member_id=1, thread_id=0, limit=10) == []
    finally:
        await db.close()


async def test_same_chat_turns_are_serialized(tmp_path: Path) -> None:
    service, db, bot, client = await make_service(tmp_path, MAX_CONCURRENT_TASKS="2")
    try:
        first = asyncio.create_task(service.run(7, "问题一"))
        await wait_until(lambda: client.active == 1)

        accepted = await service.run(7, "问题二")

        assert accepted is False
        assert any("上一条对话还在生成中" in str(message.get("text")) for message in bot.sent)
        assert await first is True
    finally:
        await db.close()
