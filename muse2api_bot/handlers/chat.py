"""Streaming chat entry points and automatic text routing."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from ..chat_service import ChatService
from ..config import Settings
from ..db import Database
from ..formatting import format_help, format_welcome
from ..intent import detect_text_intent
from ..jobs import JobManager
from ..keyboards import main_menu_keyboard
from .generation import submit_text_generation


def build_chat_router(
    settings: Settings,
    db: Database,
    chat_service: ChatService,
    manager: JobManager,
) -> Router:
    router = Router(name="chat")

    @router.message(Command("ask"))
    async def ask_command(message: Message, command: CommandObject) -> None:
        prompt = (command.args or "").strip()
        if not prompt:
            await message.answer(
                "💬 请发送问题。例如：\n/ask 这张图里有什么？\n也可以直接发送图片，并在说明里写 /ask + 问题。"
            )
            return
        if not message.from_user:
            return
        await chat_service.run(
            int(message.chat.id),
            prompt,
            member_id=message.from_user.id if message.chat.type != "private" else 0,
            thread_id=int(message.message_thread_id or 0),
            standalone=True,
            reply_to_message_id=message.message_id,
        )

    @router.message(F.text)
    async def text_router(message: Message) -> None:
        if not message.from_user:
            return
        text = (message.text or "").strip()
        if not text:
            return
        chat_id = int(message.chat.id)

        if text.startswith("/"):
            await message.answer("未知命令。发送 /help 查看可用命令。")
            return

        lowered = text.lower()
        if text in {"菜单", "menu"} or lowered in {"menu", "start"}:
            await message.answer(
                format_welcome(),
                reply_markup=main_menu_keyboard(),
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            return
        if text in {"帮助", "使用说明", "help"} or lowered in {"help"}:
            await message.answer(
                format_help(
                    allowed_user_ids_count=len(settings.allowed_user_ids),
                    max_concurrent_tasks=settings.max_concurrent_tasks,
                    max_history=settings.max_history_messages,
                ),
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            return

        if settings.auto_intent:
            intent = detect_text_intent(text)
            if intent == "image":
                await submit_text_generation(
                    message,
                    kind="image",
                    prompt=text,
                    settings=settings,
                    db=db,
                    manager=manager,
                )
                return
            if intent == "video":
                await submit_text_generation(
                    message,
                    kind="video",
                    prompt=text,
                    settings=settings,
                    db=db,
                    manager=manager,
                )
                return

        await chat_service.run(
            chat_id,
            text,
            member_id=message.from_user.id if message.chat.type != "private" else 0,
            thread_id=int(message.message_thread_id or 0),
            reply_to_message_id=message.message_id,
        )

    return router
