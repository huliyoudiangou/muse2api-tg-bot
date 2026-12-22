"""Access control and lightweight group addressing rules.

Two separate gates:

* ``ALLOWED_USER_IDS`` protects private chats (and the owner-only commands).
* ``ALLOW_GROUP_IDS`` grants members of selected groups access to ordinary
  requests, without relaxing the allowlist for private chats or group settings.

Account management has a separate, private-only administrator check.
"""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, User

from .config import Settings

Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]

GROUP_CHAT_TYPES = frozenset({"group", "supergroup"})

# Commands that change durable state for the whole chat.  In groups these stay
# with the owner/admin allowlist so a random member cannot hijack the prompt.
PRIVILEGED_GROUP_COMMANDS = frozenset(
    {
        "/system",
        "/settings",
        "/clear",
        "/reset",
        "/jobs",
        "/status",
        "/cookies",
        "/cookie",
    }
)

# Callback prefixes backed by the settings/jobs menus, i.e. the same state.
PRIVILEGED_GROUP_CALLBACKS = (
    "set:",
    "jobs:",
    "menu:settings",
    "menu:jobs",
    "menu:clear",
)


def is_group_message_addressed(
    message: Message,
    *,
    bot_username: str,
    bot_id: int | None,
) -> bool:
    """True when a group message is a command, a reply to the bot, or mentions it."""

    text = message.text or message.caption or ""
    if text.lstrip().startswith("/"):
        target = text.split(maxsplit=1)[0].partition("@")[2]
        return not target or target.lower() == bot_username.lstrip("@").lower()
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


def command_name(message: Message) -> str:
    """Return the bare command (``/status``) or an empty string."""

    text = (message.text or message.caption or "").strip()
    if not text.startswith("/"):
        return ""
    token = text.split(maxsplit=1)[0]
    return token.split("@", 1)[0].lower()


def is_privileged_group_event(event: TelegramObject) -> bool:
    """True for state-changing commands/callbacks that only admins may run."""

    if isinstance(event, Message):
        return command_name(event) in PRIVILEGED_GROUP_COMMANDS
    if isinstance(event, CallbackQuery):
        data = event.data or ""
        return data.startswith(PRIVILEGED_GROUP_CALLBACKS)
    return False


class AccessMiddleware(BaseMiddleware):
    """Restrict private chats and optionally enable carefully-gated group usage."""

    def __init__(self, settings: Settings, *, bot_username: str, bot_id: int | None) -> None:
        self.settings = settings
        self.bot_username = bot_username
        self.bot_id = bot_id
        self._last_notice: dict[tuple[int, int], float] = {}

    def _notice(self, user_id: int) -> str:
        return (
            "⛔ 此机器人未授权给你使用。\n"
            f"你的 Telegram 用户 ID：{user_id}\n"
            "请让管理员将该 ID 加入 ALLOWED_USER_IDS 后重试。"
        )

    def _once(self, chat_id: int, user_id: int) -> bool:
        now = time.monotonic()
        key = (chat_id, user_id)
        last = self._last_notice.get(key)
        if last is not None and now - last <= 60.0:
            return False
        if len(self._last_notice) >= 4096:
            self._last_notice.clear()
        self._last_notice[key] = now
        return True

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        user: User | None = getattr(event, "from_user", None)
        if user is None:
            return None

        message: Message | None = None
        if isinstance(event, Message):
            message = event
        elif isinstance(event, CallbackQuery):
            message = event.message

        if message is None:
            return None
        chat_type = message.chat.type
        in_group = chat_type in GROUP_CHAT_TYPES

        privileged = self.settings.is_privileged(user.id)
        if in_group:
            if not self.settings.allow_group_chats:
                return None
            if self.settings.group_allowed_chat_ids:
                if message.chat.id not in self.settings.group_allowed_chat_ids:
                    return None
            elif self.settings.allowed_user_ids and not privileged:
                # Preserve the old group policy until a group is explicitly shared.
                return None
        elif chat_type != "private":
            return None
        elif self.settings.allowed_user_ids and not privileged:
            # Private chats stay closed to unlisted users.
            if isinstance(event, Message):
                if self._once(message.chat.id, user.id):
                    await event.answer(self._notice(user.id))
            elif isinstance(event, CallbackQuery):
                if self._once(message.chat.id, user.id):
                    try:
                        await event.answer(self._notice(user.id), show_alert=True)
                    except Exception:  # noqa: BLE001 - authorization notice is best effort
                        pass
            return None

        if in_group and isinstance(event, Message):
            # The album collector checks the complete batch once captions arrive.
            if not is_group_media_group(event) and not is_group_message_addressed(
                event, bot_username=self.bot_username, bot_id=self.bot_id
            ):
                return None

        if in_group and not privileged and is_privileged_group_event(event):
            if isinstance(event, Message):
                if self._once(message.chat.id, user.id):
                    await event.answer("该命令仅管理员可用。")
            elif isinstance(event, CallbackQuery):
                try:
                    await event.answer("该操作仅管理员可用。", show_alert=True)
                except Exception:  # noqa: BLE001
                    pass
            return None

        return await handler(event, data)
