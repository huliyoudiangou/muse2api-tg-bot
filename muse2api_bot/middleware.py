"""Access control and lightweight group addressing rules."""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, User

from .config import Settings

Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]


def is_group_message_addressed(
    message: Message,
    *,
    bot_username: str,
    bot_id: int | None,
) -> bool:
    """True when a group message is a command, a reply to the bot, or mentions it."""

    text = message.text or message.caption or ""
    if text.lstrip().startswith("/"):
        return True
    if (
        message.reply_to_message
        and message.reply_to_message.from_user
        and bot_id is not None
        and message.reply_to_message.from_user.id == bot_id
    ):
        return True
    username = bot_username.lstrip("@").lower()
    if not username:
        return False
    return bool(re.search(rf"(?<![\w])@{re.escape(username)}(?![\w])", text, re.IGNORECASE))


def is_group_media_group(message: Message) -> bool:
    return bool(message.media_group_id)


class AccessMiddleware(BaseMiddleware):
    """Restrict access and optionally enable carefully-gated group usage."""

    def __init__(self, settings: Settings, *, bot_username: str, bot_id: int | None) -> None:
        self.settings = settings
        self.bot_username = bot_username
        self.bot_id = bot_id
        self._last_notice: dict[int, float] = {}

    def _notice(self, user_id: int) -> str:
        return (
            "⛔ 此机器人未授权给你使用。\n"
            f"你的 Telegram 用户 ID：{user_id}\n"
            "请让管理员将该 ID 加入 ALLOWED_USER_IDS 后重试。"
        )

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        user: User | None = getattr(event, "from_user", None)
        if user is None:
            return None

        if self.settings.allowed_user_ids and user.id not in self.settings.allowed_user_ids:
            if isinstance(event, Message):
                if event.chat.type == "private":
                    now = time.monotonic()
                    last = self._last_notice.get(user.id, 0.0)
                    if now - last > 60.0:
                        self._last_notice[user.id] = now
                        await event.answer(self._notice(user.id))
            elif isinstance(event, CallbackQuery):
                text = "此机器人未授权给你使用。"
                if not self.settings.allow_group_chats or (event.message and event.message.chat.type == "private"):
                    text = self._notice(user.id)
                try:
                    await event.answer(text, show_alert=True)
                except Exception:  # noqa: BLE001 - authorization notice is best effort
                    pass
            return None

        message: Message | None = None
        if isinstance(event, Message):
            message = event
        elif isinstance(event, CallbackQuery):
            message = event.message

        if message is not None and message.chat.type != "private":
            if not self.settings.allow_group_chats:
                return None
            if isinstance(event, Message):
                # Album messages arrive before the caption sometimes.  Let the
                # album collector decide once it knows the group of messages.
                if not is_group_media_group(event) and not is_group_message_addressed(
                    event,
                    bot_username=self.bot_username,
                    bot_id=self.bot_id,
                ):
                    return None

        return await handler(event, data)
