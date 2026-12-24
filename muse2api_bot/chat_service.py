"""Streaming conversation service with persistent, per-chat context."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from aiogram import Bot
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import Message

from .concurrency import TaskLimiter
from .config import Settings
from .db import Database
from .formatting import format_chat_for_telegram, split_message, truncate
from .muse_client import MuseAPIError, MuseClient, SnapshotText

logger = logging.getLogger(__name__)

STREAM_EDIT_INTERVAL = 1.2


def build_chat_messages(
    *,
    system_prompt: str,
    history: list[dict[str, str]],
    user_text: str,
    image_data_uris: list[str] | None = None,
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    if system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt.strip()})
    messages.extend(
        {"role": str(item["role"]), "content": str(item["content"])}
        for item in history
        if item.get("role") in {"user", "assistant"} and item.get("content")
    )
    if image_data_uris:
        content: list[dict[str, Any]] = [{"type": "text", "text": user_text or "请描述并分析这张图片。"}]
        for uri in image_data_uris:
            content.append({"type": "image_url", "image_url": {"url": uri}})
        messages.append({"role": "user", "content": content})
    else:
        messages.append({"role": "user", "content": user_text})
    return messages


class ChatService:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        client: MuseClient,
        bot: Bot,
        limiter: TaskLimiter | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.client = client
        self.bot = bot
        self.limiter = limiter or TaskLimiter(settings.max_concurrent_tasks)
        self._pending: set[tuple[int, int]] = set()

    async def run(
        self,
        chat_id: int,
        user_text: str,
        *,
        member_id: int = 0,
        thread_id: int = 0,
        standalone: bool = False,
        image_data_uris: list[str] | None = None,
        reply_to_message_id: int | None = None,
    ) -> bool:
        key = (chat_id, thread_id, member_id)
        if key in self._pending:
            await self.bot.send_message(
                chat_id=chat_id,
                text="你的上一条对话还在生成中或排队中，请稍等片刻。",
                reply_to_message_id=reply_to_message_id,
                disable_web_page_preview=True,
            )
            return False

        # Reserve the conversation before the first await, including time queued.
        self._pending.add(key)
        wait_notice: Message | None = None
        try:
            timeout = self.settings.chat_queue_timeout_seconds
            if timeout and self.limiter.busy:
                wait_notice = await self._wait_notice(chat_id, reply_to_message_id, thread_id)
            async with self.limiter.slot(timeout) as acquired:
                if not acquired:
                    await self._cancel_wait(chat_id, wait_notice, reply_to_message_id, thread_id)
                    wait_notice = None  # The edited timeout notice must stay visible.
                    return False
                if wait_notice is not None:
                    await self._discard_notice(wait_notice)
                    wait_notice = None
                await self._run_locked(
                    chat_id,
                    user_text,
                    member_id=member_id,
                    thread_id=thread_id,
                    standalone=standalone,
                    image_data_uris=image_data_uris,
                    reply_to_message_id=reply_to_message_id,
                )
                return True
        finally:
            self._pending.discard(key)
            if wait_notice is not None:
                await self._discard_notice(wait_notice)

    async def _wait_notice(self, chat_id: int, reply_to_message_id: int | None, thread_id: int = 0) -> Message | None:
        text = (
            f"⏳ 当前任务并发已满（{self.limiter.limit} 个），你的问题已排队"
            f"（最多等待 {self.settings.chat_queue_timeout_seconds} 秒）…"
        )
        try:
            return await self.bot.send_message(
                chat_id=chat_id,
                message_thread_id=thread_id or None,
                text=text,
                reply_to_message_id=reply_to_message_id,
                disable_web_page_preview=True,
            )
        except TelegramAPIError:
            return None

    async def _cancel_wait(
        self,
        chat_id: int,
        notice: Message | None,
        reply_to_message_id: int | None,
        thread_id: int = 0,
    ) -> None:
        text = f"⏳ 当前任务并发已达上限（{self.limiter.limit} 个），你的问题还未开始处理，请稍后再问。"
        if notice is not None:
            try:
                await notice.edit_text(text)
                return
            except TelegramAPIError:
                pass
        try:
            await self.bot.send_message(
                chat_id=chat_id,
                text=text,
                message_thread_id=thread_id or None,
                reply_to_message_id=reply_to_message_id,
                disable_web_page_preview=True,
            )
        except TelegramAPIError:
            logger.debug("Could not send chat queue notice")

    @staticmethod
    async def _discard_notice(notice: Message) -> None:
        try:
            await notice.delete()
        except TelegramAPIError:
            logger.debug("Could not delete chat queue notice")

    async def _run_locked(
        self,
        chat_id: int,
        user_text: str,
        *,
        member_id: int,
        thread_id: int,
        standalone: bool,
        image_data_uris: list[str] | None,
        reply_to_message_id: int | None,
    ) -> None:
        if standalone:
            # One-shot /ask: no prior turns and no system wrapper so Muse receives
            # the bare question, and the turn does not pollute chat history.
            messages = build_chat_messages(
                system_prompt="",
                history=[],
                user_text=user_text,
                image_data_uris=image_data_uris,
            )
        else:
            chat = await self.db.get_chat_settings(chat_id, thread_id=thread_id)
            history = await self.db.get_history(
                chat_id, member_id=member_id, thread_id=thread_id, limit=self.settings.max_history_messages
            )
            messages = build_chat_messages(
                system_prompt=chat.system_prompt,
                history=history,
                user_text=user_text,
                image_data_uris=image_data_uris,
            )
        placeholder: Message | None = None
        chunks: list[str] = []
        try:
            placeholder = await self.bot.send_message(
                chat_id=chat_id,
                text="⏳ 思考中…",
                message_thread_id=thread_id or None,
                reply_to_message_id=reply_to_message_id,
                disable_web_page_preview=True,
            )
            await self._typing(chat_id)

            last_edit = 0.0
            async for delta in self.client.stream_chat(
                messages,
                model=self.settings.muse_chat_model,
                timeout=float(self.settings.muse_chat_timeout_seconds),
            ):
                if isinstance(delta, SnapshotText):
                    chunks = [str(delta)]
                else:
                    chunks.append(delta)
                now = time.monotonic()
                if placeholder is not None and (now - last_edit >= STREAM_EDIT_INTERVAL or last_edit == 0.0):
                    preview = "".join(chunks)
                    preview = format_chat_for_telegram(preview)
                    if preview:
                        await self._edit_safe(
                            placeholder,
                            truncate(preview, 3700) + ("" if len(preview) <= 3700 else "\n\n…"),
                        )
                    last_edit = now

            final = format_chat_for_telegram("".join(chunks))
            if not final.strip():
                if placeholder is not None:
                    await self._edit_safe(placeholder, "模型没有返回内容，请稍后重试。")
                return

            await self._deliver_final(placeholder, chat_id, final, thread_id=thread_id)
            if standalone:
                return
            user_record = user_text
            if image_data_uris:
                user_record = f"{user_text or '请描述并分析这张图片。'}\n[附带 {len(image_data_uris)} 张图片]"
            await self.db.add_message(
                chat_id,
                "user",
                user_record or "（空消息）",
                member_id=member_id,
                thread_id=thread_id,
                max_messages=self.settings.max_history_messages,
            )
            await self.db.add_message(
                chat_id,
                "assistant",
                final,
                member_id=member_id,
                thread_id=thread_id,
                max_messages=self.settings.max_history_messages,
            )
        except asyncio.CancelledError:
            raise
        except MuseAPIError as exc:
            partial = "".join(chunks).strip()
            if partial:
                await self._show_interrupted(placeholder, chat_id, partial, exc.user_message())
            else:
                await self._show_error(placeholder, chat_id, exc.user_message())
        except Exception:  # noqa: BLE001
            logger.exception("Chat request failed in chat %s", chat_id)
            await self._show_error(
                placeholder,
                chat_id,
                "对话请求失败，请稍后重试。如果问题持续存在，请检查 Muse2API 服务日志。",
            )

    async def _typing(self, chat_id: int) -> None:
        try:
            await self.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
        except TelegramAPIError:
            pass

    async def _deliver_final(self, placeholder: Message | None, chat_id: int, final: str, thread_id: int = 0) -> None:
        pieces = split_message(final)
        delivered = False
        if placeholder is not None:
            delivered = await self._edit_safe(placeholder, pieces[0])
        if not delivered:
            await self.bot.send_message(
                chat_id=chat_id, text=pieces[0], message_thread_id=thread_id or None, disable_web_page_preview=True
            )
        for piece in pieces[1:]:
            await self.bot.send_message(
                chat_id=chat_id, text=piece, message_thread_id=thread_id or None, disable_web_page_preview=True
            )

    async def _edit_safe(self, message: Message, text: str) -> bool:
        try:
            await self.bot.edit_message_text(
                chat_id=message.chat.id,
                message_id=message.message_id,
                text=truncate(text, 4000),
                disable_web_page_preview=True,
            )
            return True
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return True
            logger.debug("Could not edit chat placeholder: %s", exc)
            return False
        except TelegramAPIError as exc:
            logger.debug("Could not edit chat placeholder: %s", exc)
            return False

    async def _show_interrupted(self, placeholder: Message | None, chat_id: int, partial: str, message: str) -> None:
        text = f"{truncate(partial, 3000)}\n\n⚠️ 响应中断：{truncate(message, 600)}"
        delivered = False
        if placeholder is not None:
            delivered = await self._edit_safe(placeholder, text)
        if not delivered:
            try:
                await self.bot.send_message(chat_id=chat_id, text=truncate(text, 4000))
            except TelegramAPIError:
                logger.debug("Could not send interrupted chat message")

    async def _show_error(self, placeholder: Message | None, chat_id: int, message: str) -> None:
        text = f"❌ {truncate(message, 900)}"
        delivered = False
        if placeholder is not None:
            delivered = await self._edit_safe(placeholder, text)
        if not delivered:
            try:
                await self.bot.send_message(chat_id=chat_id, text=text, disable_web_page_preview=True)
            except TelegramAPIError:
                logger.debug("Could not send chat error message")
