from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram.types import CallbackQuery, Chat, Document, Message, User

from muse2api_bot.config import Settings
from muse2api_bot.handlers.cookie import build_cookie_router
from muse2api_bot.middleware import AccessMiddleware


def build_settings(tmp_path: Path, **overrides: str) -> Settings:
    env = {
        "TELEGRAM_BOT_TOKEN": "123:token",
        "MUSE_API_BASE": "https://muse.example.com/v1",
        "MUSE_API_KEY": "m2a_test",
        "BOT_DATA_DIR": str(tmp_path),
    }
    env.update(overrides)
    return Settings.from_env(env)


def make_message(
    *,
    user_id: int = 1,
    chat_type: str = "private",
    chat_id: int = 1,
    text: str = "hello",
    media_group_id: str | None = None,
    reply_to_bot: bool = False,
) -> Message:
    user = User(id=user_id, is_bot=False, first_name="member")
    chat = Chat(id=chat_id, type=chat_type)  # type: ignore[arg-type]
    reply = None
    if reply_to_bot:
        reply = Message.model_construct(
            message_id=2,
            date=datetime(2026, 1, 1),
            chat=chat,
            from_user=User(id=99, is_bot=True, first_name="bot"),
            text="previous answer",
        )
    return Message.model_construct(
        message_id=1,
        date=datetime(2026, 1, 1),
        chat=chat,
        from_user=user,
        text=text,
        reply_to_message=reply,
        media_group_id=media_group_id,
    )


@pytest.fixture
def replies(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []

    async def fake_answer(self: Message, text: str, **kwargs: object) -> None:
        sent.append(text)

    monkeypatch.setattr(Message, "answer", fake_answer)
    return sent


@pytest.mark.parametrize("kind", ["/cookies", "/cookie scan", "text", "document"])
@pytest.mark.parametrize(("uid", "chat_type"), [(2, "private"), (1, "supergroup"), (2, "supergroup")])
async def test_account_management_rejects_non_admin_or_non_private(
    tmp_path: Path, replies: list[str], uid: int, chat_type: str, kind: str
) -> None:
    settings = build_settings(tmp_path, ALLOWED_USER_IDS="1,2", COOKIE_ADMIN_USER_IDS="1")
    db, client, importer = Mock(), Mock(), Mock()
    bot = Mock(download=AsyncMock())
    router = build_cookie_router(settings, db, client, importer)
    message = make_message(user_id=uid, chat_type=chat_type, text=kind)
    if kind == "document":
        doc = Document(file_id="offline", file_unique_id="dummy", file_name="test.txt")
        message = message.model_copy(update={"document": doc, "text": None})
    elif kind == "text":
        message = message.model_copy(update={"text": "hatch_sess=offline-test"})
    await router.propagate_event("message", message, bot=bot)
    assert replies and ("管理员" in replies[-1] or "只支持私聊" in replies[-1])
    assert not db.mock_calls and not client.mock_calls and not importer.mock_calls
    bot.download.assert_not_awaited()


async def dispatch(middleware: AccessMiddleware, message: Message | CallbackQuery) -> tuple[bool, list[str]]:
    handled: list[str] = []

    async def handler(event: object, data: dict[str, object]) -> str:
        handled.append(getattr(event, "text", ""))
        return "ok"

    result = await middleware(handler, message, {})  # type: ignore[arg-type]
    return result == "ok", handled


def middleware_for(settings: Settings) -> AccessMiddleware:
    return AccessMiddleware(settings, bot_username="muse_bot", bot_id=99)


async def test_private_chats_keep_the_allowlist(tmp_path: Path, replies: list[str]) -> None:
    settings = build_settings(tmp_path, ALLOWED_USER_IDS="1")
    middleware = middleware_for(settings)

    allowed, _ = await dispatch(middleware, make_message(user_id=1))
    assert allowed is True

    blocked, _ = await dispatch(middleware, make_message(user_id=2))
    assert blocked is False
    assert any("未授权" in text for text in replies)


async def test_private_chat_without_allowlist_is_open(tmp_path: Path, replies: list[str]) -> None:
    settings = build_settings(tmp_path)
    middleware = middleware_for(settings)
    allowed, _ = await dispatch(middleware, make_message(user_id=4242))
    assert allowed is True
    assert replies == []


async def test_group_usage_is_disabled_by_default(tmp_path: Path, replies: list[str]) -> None:
    settings = build_settings(tmp_path, ALLOWED_USER_IDS="1")
    middleware = middleware_for(settings)
    blocked, _ = await dispatch(
        middleware, make_message(user_id=2, chat_type="supergroup", chat_id=-100, text="/ask hi")
    )
    assert blocked is False
    assert replies == []


async def test_upgrade_does_not_open_every_group(tmp_path: Path, replies: list[str]) -> None:
    settings = build_settings(tmp_path, ALLOWED_USER_IDS="1", ALLOW_GROUP_CHATS="true")
    middleware = middleware_for(settings)
    for uid, text, expected in ((2, "/ask test", False), (1, "/id", True), (1, "/img@other_bot test", False)):
        msg = make_message(user_id=uid, chat_type="group", chat_id=-100, text=text)
        handled, _ = await dispatch(middleware, msg)
        assert handled is expected


async def test_open_private_chats_do_not_grant_group_admin_rights(tmp_path: Path, replies: list[str]) -> None:
    middleware = middleware_for(build_settings(tmp_path, ALLOW_GROUP_CHATS="true", ALLOW_GROUP_IDS="-100"))
    msg = make_message(user_id=2, chat_type="group", chat_id=-100, text="/system new")
    assert not (await dispatch(middleware, msg))[0]
    assert any("仅管理员可用" in text for text in replies)


@pytest.mark.parametrize("data", ["set:ir:1:1", "jobs:refresh", "menu:clear", "menu:settings", "menu:jobs"])
async def test_group_buttons_enforce_same_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: str
) -> None:
    settings = build_settings(tmp_path, ALLOWED_USER_IDS="1", ALLOW_GROUP_CHATS="true", ALLOW_GROUP_IDS="-100")
    middleware = middleware_for(settings)
    message = make_message(chat_type="group", chat_id=-100)
    answers = []

    async def answer(_self, text, **kwargs):
        answers.append(text)

    monkeypatch.setattr(CallbackQuery, "answer", answer)
    for uid in (2, 1):
        callback = CallbackQuery(
            id="cb",
            from_user=User(id=uid, first_name="User", is_bot=False),
            chat_instance="group",
            message=message,
            data=data,
        )
        ok, _ = await dispatch(middleware, callback)
        assert ok is (uid == 1)
    assert answers == ["该操作仅管理员可用。"]


async def test_group_members_bypass_the_private_allowlist(tmp_path: Path, replies: list[str]) -> None:
    settings = build_settings(tmp_path, ALLOWED_USER_IDS="1", ALLOW_GROUP_CHATS="true", ALLOW_GROUP_IDS="-100")
    middleware = middleware_for(settings)

    addressed, _ = await dispatch(
        middleware,
        make_message(user_id=2, chat_type="supergroup", chat_id=-100, text="/ask hi"),
    )
    assert addressed is True

    mentioned, _ = await dispatch(
        middleware,
        make_message(user_id=3, chat_type="supergroup", chat_id=-100, text="@muse_bot 画只猫"),
    )
    assert mentioned is True

    replied, _ = await dispatch(
        middleware,
        make_message(user_id=4, chat_type="supergroup", chat_id=-100, reply_to_bot=True),
    )
    assert replied is True


async def test_group_ignores_unaddressed_chatter(tmp_path: Path, replies: list[str]) -> None:
    settings = build_settings(tmp_path, ALLOW_GROUP_CHATS="true")
    middleware = middleware_for(settings)
    blocked, _ = await dispatch(
        middleware,
        make_message(user_id=2, chat_type="group", chat_id=-50, text="今天天气不错"),
    )
    assert blocked is False


async def test_group_allowlist_restricts_chats(tmp_path: Path, replies: list[str]) -> None:
    settings = build_settings(
        tmp_path,
        ALLOW_GROUP_CHATS="true",
        ALLOW_GROUP_IDS="-100",
    )
    middleware = middleware_for(settings)

    inside, _ = await dispatch(
        middleware,
        make_message(user_id=2, chat_type="supergroup", chat_id=-100, text="/ask hi"),
    )
    assert inside is True

    outside, _ = await dispatch(
        middleware,
        make_message(user_id=2, chat_type="supergroup", chat_id=-200, text="/ask hi"),
    )
    assert outside is False


@pytest.mark.parametrize("command", ["/system 你是一个猫", "/settings", "/clear", "/jobs", "/status"])
async def test_owner_only_commands_in_groups(tmp_path: Path, replies: list[str], command: str) -> None:
    settings = build_settings(tmp_path, ALLOWED_USER_IDS="1", ALLOW_GROUP_CHATS="true", ALLOW_GROUP_IDS="-100")
    middleware = middleware_for(settings)

    member_ok, _ = await dispatch(
        middleware,
        make_message(user_id=2, chat_type="supergroup", chat_id=-100, text=command),
    )
    assert member_ok is False
    assert any("仅管理员可用" in text for text in replies)

    owner_ok, _ = await dispatch(
        middleware,
        make_message(user_id=1, chat_type="supergroup", chat_id=-100, text=command),
    )
    assert owner_ok is True


async def test_group_command_mention_suffix_is_still_owner_only(tmp_path: Path, replies: list[str]) -> None:
    settings = build_settings(tmp_path, ALLOWED_USER_IDS="1", ALLOW_GROUP_CHATS="true", ALLOW_GROUP_IDS="-100")
    middleware = middleware_for(settings)
    blocked, _ = await dispatch(
        middleware,
        make_message(user_id=2, chat_type="supergroup", chat_id=-100, text="/status@muse_bot"),
    )
    assert blocked is False
    assert any("仅管理员可用" in text for text in replies)
