"""Duplicate cookie account grouping, longest-expiry retention and button confirmation."""

from __future__ import annotations

from datetime import datetime

from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from muse2api_bot.config import Settings
from muse2api_bot.cookie_import import CookieImportService, find_duplicate_groups
from muse2api_bot.db import Database
from muse2api_bot.handlers.common import build_common_router
from muse2api_bot.handlers.cookie import build_cookie_router
from muse2api_bot.middleware import AccessMiddleware


def test_find_duplicate_groups_keeps_longest_expiry() -> None:
    accounts = [
        {
            "id": "short",
            "label": "a",
            "sess_hash": "s1",
            "sess_expires_at": 1000,
            "expires_at": 900,
            "ok": True,
        },
        {
            "id": "long",
            "label": "b",
            "sess_hash": "s1",
            "sess_expires_at": 5000,
            "expires_at": 2000,
            "ok": True,
        },
        {
            "id": "mid",
            "label": "c",
            "sess_hash": "s1",
            "sess_expires_at": 3000,
            "expires_at": 8000,  # higher vml expiry must NOT beat longer session expiry
            "ok": True,
        },
        {"id": "other", "label": "d", "sess_hash": "s2", "sess_expires_at": 1, "ok": True},
        {"id": "nomatch", "label": "e", "sess_expires_at": 99999, "ok": True},
    ]
    groups = find_duplicate_groups(accounts)
    assert len(groups) == 1
    assert groups[0].keep["id"] == "long"
    assert {x["id"] for x in groups[0].remove} == {"short", "mid"}


def test_tiebreak_prefers_healthy_enabled() -> None:
    accounts = [
        {"id": "disabled", "sess_hash": "s1", "sess_expires_at": 100, "enabled": False, "ok": True},
        {"id": "healthy", "sess_hash": "s1", "sess_expires_at": 100, "enabled": True, "ok": True},
    ]
    groups = find_duplicate_groups(accounts)
    assert groups[0].keep["id"] == "healthy"


class PoolClient:
    def __init__(self, accounts):
        self.accounts = accounts
        self.deleted = []

    async def list_accounts(self):
        return [dict(a) for a in self.accounts]

    async def delete_account(self, account_id):
        self.deleted.append(account_id)
        self.accounts = [a for a in self.accounts if a["id"] != account_id]
        return {"deleted": True, "id": account_id}


async def test_dedup_button_confirmation_keeps_longest(tmp_path, monkeypatch) -> None:
    settings = Settings.from_env(
        {
            "TELEGRAM_BOT_TOKEN": "123456:token",
            "MUSE_API_BASE": "https://muse.example.com/v1",
            "MUSE_API_KEY": "k",
            "BOT_DATA_DIR": str(tmp_path),
            "ALLOWED_USER_IDS": "1",
            "COOKIE_ADMIN_USER_IDS": "1",
            "COOKIE_TEST_ON_IMPORT": "false",
        }
    )
    db = Database(tmp_path / "dup.sqlite3")
    await db.initialize()
    client = PoolClient(
        [
            {
                "id": "acc_short",
                "label": "same-file-1",
                "sess_hash": "duphash",
                "sess_expires_at": 2000,
                "expires_at": 2000,
                "ok": True,
            },
            {
                "id": "acc_long",
                "label": "same-file-2",
                "sess_hash": "duphash",
                "sess_expires_at": 9000,
                "expires_at": 9000,
                "ok": True,
            },
            {
                "id": "acc_unique",
                "label": "unique",
                "sess_hash": "otherhash",
                "sess_expires_at": 500,
                "expires_at": 500,
                "ok": True,
            },
        ]
    )
    await db.upsert_cookie_import(source="folder", label="same-file-1", account_id="acc_short", cookie_hash="hashshort")
    service = CookieImportService(settings, db, client)  # type: ignore[arg-type]

    answers = []
    edits = []

    async def fake_answer(self, text, **kwargs):
        answers.append((text, kwargs.get("reply_markup")))
        return None

    async def fake_edit(self, text, **kwargs):
        edits.append((text, kwargs.get("reply_markup")))
        return True

    async def fake_cb_answer(self, *args, **kwargs):
        return True

    monkeypatch.setattr(Message, "answer", fake_answer)
    monkeypatch.setattr(Message, "edit_text", fake_edit)
    monkeypatch.setattr(CallbackQuery, "answer", fake_cb_answer)

    dp = Dispatcher()
    access = AccessMiddleware(settings, bot_username="bot", bot_id=99)
    dp.message.outer_middleware(access)
    dp.callback_query.outer_middleware(access)
    dp.include_router(build_cookie_router(settings, db, client, service))
    dp.include_router(build_common_router(settings, db, client))
    bot = Bot("123456:token")

    async def cmd(text):
        msg = Message.model_construct(
            message_id=1,
            date=datetime(2026, 1, 1),
            chat=Chat(id=1, type="private"),
            from_user=User(id=1, is_bot=False, first_name="a"),
            text=text,
        )
        await dp.feed_update(bot, Update(update_id=1, message=msg))

    async def click(data):
        msg = Message.model_construct(
            message_id=2,
            date=datetime(2026, 1, 1),
            chat=Chat(id=1, type="private"),
            from_user=User(id=1, is_bot=False, first_name="a"),
            text="c",
        )
        cb = CallbackQuery(
            id="cb", from_user=User(id=1, is_bot=False, first_name="a"), chat_instance="x", message=msg, data=data
        )
        await dp.feed_update(bot, Update(update_id=2, callback_query=cb))

    try:
        # 1) Command /cookies dup -> confirmation card; cancel leaves everything intact.
        await cmd("/cookies dup")
        text, kb = answers[-1]
        assert "same-file-2" in text and "acc_long" in text  # kept
        assert "acc_short" in text and "🗑" in text  # marked for deletion
        assert "acc_unique" not in text
        assert kb is not None
        cancel_data = kb.inline_keyboard[1][0].callback_data
        assert client.deleted == []
        await click(cancel_data)
        assert client.deleted == []

        # 2) Button on /cookies status -> click dedup -> confirm -> keeps acc_long only.
        await cmd("/cookies")
        status_kb = answers[-1][1]
        dup_btn = status_kb.inline_keyboard[0][0].callback_data
        assert dup_btn == "ck:dup"
        await click(dup_btn)
        await click(edits[-1][1].inline_keyboard[0][0].callback_data)
        assert client.deleted == ["acc_short"], client.deleted
        assert {a["id"] for a in client.accounts} == {"acc_long", "acc_unique"}
        # Tombstone recorded for removed duplicate so its folder label isn't blindly revived.
        rec = await db.get_cookie_import("folder", "same-file-1")
        assert rec is not None and rec["account_id"] == ""
    finally:
        await bot.session.close()
        await db.close()
