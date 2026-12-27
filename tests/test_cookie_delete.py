"""Interactive confirmation tests for deleting invalid or specific cookie accounts."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from muse2api_bot.config import Settings
from muse2api_bot.cookie_import import CookieImportService
from muse2api_bot.db import Database
from muse2api_bot.handlers.chat import build_chat_router
from muse2api_bot.handlers.common import build_common_router
from muse2api_bot.handlers.cookie import build_cookie_router
from muse2api_bot.middleware import AccessMiddleware


class PoolClient:
    def __init__(self, accounts: list[dict]) -> None:
        self.accounts = accounts
        self.deleted: list[str] = []

    async def list_accounts(self):
        return [dict(a) for a in self.accounts]

    async def delete_account(self, account_id: str):
        self.deleted.append(account_id)
        self.accounts = [a for a in self.accounts if a["id"] != account_id]
        return {"deleted": True, "id": account_id}


async def make_env(tmp_path, monkeypatch):
    settings = Settings.from_env(
        {
            "TELEGRAM_BOT_TOKEN": "123456:token",
            "MUSE_API_BASE": "https://muse.example.com/v1",
            "MUSE_API_KEY": "k",
            "BOT_DATA_DIR": str(tmp_path),
            "ALLOWED_USER_IDS": "1,2",
            "COOKIE_ADMIN_USER_IDS": "1",
            "COOKIE_TEST_ON_IMPORT": "false",
        }
    )
    db = Database(tmp_path / "del.sqlite3")
    await db.initialize()
    client = PoolClient(
        [
            {"id": "aid_bad_001", "label": "dead-main", "ok": False, "cookie_count": 4, "enabled": False},
            {"id": "aid_bad_002", "label": "dead-video", "ok": False, "cookie_count": 3, "enabled": True},
            {"id": "aid_ok_0001", "label": "good-main", "ok": True, "cookie_count": 5, "enabled": True},
            {"id": "aid_wait_001", "label": "slow-check", "ok": None, "cookie_count": 4, "enabled": True},
        ]
    )
    service = CookieImportService(settings, db, client)  # type: ignore[arg-type]

    answers = []

    async def fake_answer(self: Message, text: str, **kwargs):
        answers.append((text, kwargs.get("reply_markup")))
        return SimpleNamespace(edit_text=None)

    edits: list[tuple[str, object]] = []

    async def fake_msg_edit(self: Message, text: str, **kwargs):
        edits.append((text, kwargs.get("reply_markup")))
        return self

    callback_answers: list[tuple[str, bool]] = []

    async def fake_cb_answer(self: CallbackQuery, text: str = "", show_alert: bool = False, **kwargs):
        callback_answers.append((text, show_alert))
        return True

    monkeypatch.setattr(Message, "answer", fake_answer)
    monkeypatch.setattr(Message, "edit_text", fake_msg_edit)
    monkeypatch.setattr(CallbackQuery, "answer", fake_cb_answer)

    dp = Dispatcher()
    access = AccessMiddleware(settings, bot_username="bot", bot_id=99)
    dp.message.outer_middleware(access)
    dp.callback_query.outer_middleware(access)
    dp.include_router(build_cookie_router(settings, db, client, service))
    dp.include_router(build_common_router(settings, db, client))
    dp.include_router(build_chat_router(settings, db, None, None))

    bot = Bot("123456:token")

    async def send_command(uid: int, text: str):
        msg = Message.model_construct(
            message_id=100,
            date=datetime(2026, 1, 1),
            chat=Chat(id=uid, type="private"),
            from_user=User(id=uid, is_bot=False, first_name="u"),
            text=text,
        )
        await dp.feed_update(bot, Update(update_id=1, message=msg))

    async def click(uid: int, data: str):
        msg = Message.model_construct(
            message_id=101,
            date=datetime(2026, 1, 1),
            chat=Chat(id=uid, type="private"),
            from_user=User(id=1, is_bot=False, first_name="admin"),
            text="confirm",
        )
        cb = CallbackQuery(
            id="cb1",
            from_user=User(id=uid, is_bot=False, first_name="u"),
            chat_instance="priv",
            message=msg,
            data=data,
        )
        update = Update(update_id=2, callback_query=cb)
        await dp.feed_update(bot, update)

    return dp, bot, client, db, answers, edits, callback_answers, send_command, click


async def test_clear_invalid_confirm_cancel_and_execute(tmp_path, monkeypatch) -> None:
    _dp, bot, client, db, answers, edits, _cb_answers, send_command, click = await make_env(tmp_path, monkeypatch)
    try:
        await send_command(1, "/cookies clear")
        confirm_text, kb = answers[-1]
        assert "dead-main" in confirm_text and "aid_bad_001" in confirm_text
        assert "dead-video" in confirm_text
        assert "good-main" not in confirm_text and "slow-check" not in confirm_text
        cb_data = kb.inline_keyboard[0][0].callback_data
        assert cb_data.startswith("ck:c:")
        assert client.deleted == []

        # Non-cookie-admin (allowed in ALLOWED_USER_IDS, not in COOKIE_ADMIN_USER_IDS) cannot confirm.
        await click(2, cb_data)
        assert client.deleted == []

        # First confirm executes and removes exactly the 2 invalid accounts.
        await click(1, cb_data)
        assert set(client.deleted) == {"aid_bad_001", "aid_bad_002"}
        assert client.deleted.count("aid_bad_001") == 1
        remaining = [a["label"] for a in client.accounts]
        assert remaining == ["good-main", "slow-check"]
        assert any("已删除 2 个" in text for text, _ in edits)

        # Clicking confirm again does nothing (token single-use).
        await click(1, cb_data)
        assert len(client.deleted) == 2

        # Cancel flow on specific account keeps it.
        await send_command(1, "/cookies del good-main")
        _, kb2 = answers[-1]
        cancel_data = kb2.inline_keyboard[1][0].callback_data
        assert cancel_data.startswith("ck:x:")
        await click(1, cancel_data)
        assert "aid_ok_0001" not in client.deleted

        # Specific account confirm flow deletes only that account.
        await send_command(1, "/cookies del good-main")
        text3, kb3 = answers[-1]
        assert "good-main" in text3 and "aid_ok_0001" in text3
        await click(1, kb3.inline_keyboard[0][0].callback_data)
        assert client.deleted[-1] == "aid_ok_0001"
    finally:
        await bot.session.close()
        await db.close()


async def test_clear_invalid_without_invalid_accounts(tmp_path, monkeypatch) -> None:
    _dp, bot, client, db, answers, _edits, _ca, send_command, _click = await make_env(tmp_path, monkeypatch)
    try:
        client.accounts = [a for a in client.accounts if a["ok"] is not False]
        await send_command(1, "/cookies clear")
        assert "没有已确认失效" in answers[-1][0]
        assert client.deleted == []
    finally:
        await bot.session.close()
        await db.close()
