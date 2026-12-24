"""Incoming reference media handles including private-chat albums."""

from __future__ import annotations

import asyncio
import logging
import shutil
import uuid
from dataclasses import dataclass, field

from aiogram import Bot, F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.types import Message

from ..chat_service import ChatService
from ..config import Settings
from ..db import Database
from ..formatting import format_queue_ack
from ..intent import (
    build_generation_params,
    default_prompt,
    resolve_caption_action,
)
from ..jobs import JobManager
from ..media import (
    IncomingMedia,
    MediaPreparationError,
    UnsupportedMediaError,
    build_chat_image_payload,
    incoming_media_from_message,
    new_job_id,
    refs_dir,
    remove_refs_dir,
    save_media_items,
)
from ..middleware import is_group_message_addressed
from ..submission import (
    edit_status_error,
    ensure_capacity,
    send_preparing_status,
    submit_generation,
)

logger = logging.getLogger(__name__)

MEDIA_FILTER = F.photo | F.video | F.animation | F.audio | F.voice | F.video_note | F.document


@dataclass(slots=True)
class MediaBatch:
    chat_id: int
    user_id: int
    chat_type: str
    media_group_id: str | None
    thread_id: int = 0
    messages: list[Message] = field(default_factory=list)
    caption: str = ""
    addressed: bool = False

    @property
    def first_message_id(self) -> int:
        return min(message.message_id for message in self.messages)

    @property
    def representative(self) -> Message:
        return min(self.messages, key=lambda message: message.message_id)


class MediaGroupCollector:
    """Debounce Telegram albums into a single request."""

    def __init__(
        self,
        callback,
        *,
        delay: float = 0.9,
        bot_username: str = "",
        bot_id: int | None = None,
    ) -> None:
        self.callback = callback
        self.delay = delay
        self.bot_username = bot_username
        self.bot_id = bot_id
        self._batches: dict[tuple[int, str], MediaBatch] = {}
        self._timers: dict[tuple[int, str], asyncio.Task[None]] = {}

    async def add(self, message: Message) -> None:
        if not message.media_group_id or not message.from_user:
            return
        key = (int(message.chat.id), message.media_group_id)
        batch = self._batches.get(key)
        if batch is None:
            batch = MediaBatch(
                chat_id=int(message.chat.id),
                user_id=int(message.from_user.id),
                chat_type=message.chat.type,
                media_group_id=message.media_group_id,
                thread_id=int(message.message_thread_id or 0),
            )
            self._batches[key] = batch
        batch.messages.append(message)
        if message.caption and not batch.caption:
            batch.caption = message.caption.strip()
        if message.chat.type == "private" or is_group_message_addressed(
            message, bot_username=self.bot_username, bot_id=self.bot_id
        ):
            batch.addressed = True
        timer = self._timers.pop(key, None)
        if timer is not None:
            timer.cancel()
        self._timers[key] = asyncio.create_task(self._flush_after(key))

    async def _flush_after(self, key: tuple[int, str]) -> None:
        try:
            await asyncio.sleep(self.delay)
            batch = self._batches.pop(key, None)
            self._timers.pop(key, None)
            if batch is None:
                return
            if batch.chat_type != "private" and not batch.addressed:
                return
            await self.callback(batch)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Media album processing failed")

    async def close(self) -> None:
        for timer in self._timers.values():
            timer.cancel()
        if self._timers:
            await asyncio.gather(*self._timers.values(), return_exceptions=True)
        self._timers.clear()
        self._batches.clear()


def build_media_router(
    settings: Settings,
    db: Database,
    chat_service: ChatService,
    manager: JobManager,
    *,
    bot: Bot,
    bot_username: str,
    bot_id: int | None,
) -> tuple[Router, MediaGroupCollector]:
    router = Router(name="media")

    async def handle_batch(batch: MediaBatch) -> None:
        if not batch.messages or not batch.messages[0].from_user:
            return
        representative = batch.representative
        try:
            items: list[IncomingMedia] = []
            for message in sorted(batch.messages, key=lambda item: item.message_id):
                item = incoming_media_from_message(message)
                if item is not None:
                    items.append(item)
        except UnsupportedMediaError as exc:
            await representative.answer(f"❌ {exc}")
            return
        except Exception:  # noqa: BLE001
            logger.exception("Could not classify incoming media")
            await representative.answer("❌ 无法读取该媒体，请重新发送。")
            return
        if not items:
            return

        ref_kinds = [item.kind for item in items]
        action, prompt = resolve_caption_action(batch.caption, ref_kinds)
        if action == "chat":
            await handle_vision_chat(batch, items, prompt)
            return
        await handle_media_generation(batch, items, action, prompt)

    async def handle_vision_chat(batch: MediaBatch, items: list[IncomingMedia], prompt: str) -> None:
        if any(item.kind != "image" for item in items):
            await batch.representative.answer(
                "❌ 看图问答只支持图片。视频、音频或文档请用 /vid 或 /img 作为生成参考素材。"
            )
            return
        temp = settings.data_dir / "tmp" / "chat" / uuid.uuid4().hex
        try:
            refs = await save_media_items(
                bot,
                items,
                data_dir=settings.data_dir,
                destination=temp,
                settings=settings,
            )
            image_uris = await build_chat_image_payload(refs, data_dir=settings.data_dir)
        except (MediaPreparationError, UnsupportedMediaError) as exc:
            await batch.representative.answer(f"❌ 图片处理失败：{exc}")
            return
        except Exception:  # noqa: BLE001
            logger.exception("Could not prepare chat image refs")
            await batch.representative.answer("❌ 图片处理失败，请重新发送。")
            return
        try:
            await chat_service.run(
                batch.chat_id,
                prompt or "请描述并分析这张图片。",
                member_id=batch.user_id if batch.chat_type != "private" else 0,
                thread_id=batch.thread_id,
                standalone=batch.caption.lstrip().startswith("/ask"),
                image_data_uris=image_uris,
                reply_to_message_id=batch.first_message_id,
            )
        finally:
            shutil.rmtree(temp, ignore_errors=True)

    async def handle_media_generation(
        batch: MediaBatch,
        items: list[IncomingMedia],
        action: str,
        prompt: str,
    ) -> None:
        representative = batch.representative
        if not await ensure_capacity(representative, manager):
            return
        prompt = prompt.strip() or default_prompt(action)
        chat = await db.get_chat_settings(batch.chat_id, thread_id=batch.thread_id)
        params = build_generation_params(
            action,
            prompt,
            settings,
            image_ratio=chat.image_ratio,
            video_ratio=chat.video_ratio,
            video_duration=chat.video_duration,
            video_mode=chat.video_mode,
            ref_kinds=[item.kind for item in items],
        )
        job_id = new_job_id(action)
        status: Message | None = None
        refs: list[dict] = []
        try:
            status = await send_preparing_status(representative)
            refs = await save_media_items(
                bot,
                items,
                data_dir=settings.data_dir,
                destination=refs_dir(settings.data_dir, job_id),
                settings=settings,
            )
        except (MediaPreparationError, UnsupportedMediaError) as exc:
            if status is not None:
                await edit_status_error(status, f"❌ 参考素材处理失败：{exc}")
            else:
                await representative.answer(f"❌ 参考素材处理失败：{exc}")
            await asyncio.to_thread(remove_refs_dir, settings.data_dir, job_id)
            return
        except Exception:  # noqa: BLE001
            logger.exception("Could not prepare media references")
            if status is not None:
                await edit_status_error(status, "❌ 参考素材处理失败，请重新发送。")
            await asyncio.to_thread(remove_refs_dir, settings.data_dir, job_id)
            return

        if status is None:
            await representative.answer("❌ 无法创建任务状态消息，请稍后重试。")
            await asyncio.to_thread(remove_refs_dir, settings.data_dir, job_id)
            return

        try:
            await status.edit_text(
                format_queue_ack(job_id, action),
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except TelegramAPIError:
            pass

        await submit_generation(
            manager,
            settings,
            message=representative,
            job_id=job_id,
            kind=action,
            prompt=prompt,
            params=params,
            refs=refs,
            status_message=status,
        )

    collector = MediaGroupCollector(
        handle_batch,
        bot_username=bot_username,
        bot_id=bot_id,
    )

    @router.message(MEDIA_FILTER)
    async def media_message(message: Message) -> None:
        if not message.media_group_id:
            if not message.from_user:
                return
            await handle_batch(
                MediaBatch(
                    chat_id=int(message.chat.id),
                    user_id=int(message.from_user.id),
                    chat_type=message.chat.type,
                    media_group_id=None,
                    thread_id=int(message.message_thread_id or 0),
                    messages=[message],
                    caption=(message.caption or "").strip(),
                    addressed=message.chat.type == "private"
                    or is_group_message_addressed(message, bot_username=bot_username, bot_id=bot_id),
                )
            )
            return
        await collector.add(message)

    @router.message(F.sticker)
    async def sticker_message(message: Message) -> None:
        await message.answer(
            "暂不支持直接使用贴纸。请发送图片、视频、音频或 pdf/doc/docx 文档；贴纸也可以先保存为图片后发送。"
        )

    return router, collector
