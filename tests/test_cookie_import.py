from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from muse2api_bot.config import Settings
from muse2api_bot.cookie_import import (
    CookieImportService,
    ImportOutcome,
    cookie_hash,
    looks_like_cookie_document,
    looks_like_cookie_text,
    parse_cookie_pairs,
    parse_cookie_payload,
    sanitize_label,
)
from muse2api_bot.db import Database
from muse2api_bot.handlers.cookie import (
    CookieDocumentFilter,
    CookieTextFilter,
    _format_outcomes,
)
from muse2api_bot.muse_client import MuseClient


class FakeMuseClient:
    def __init__(self) -> None:
        self.accounts: list[dict] = []
        self.counter = 0

    async def list_accounts(self) -> list[dict]:
        return [dict(account) for account in self.accounts]

    async def add_account(self, *, label: str, cookies: dict, expires: dict) -> dict:
        self.counter += 1
        account_id = f"acc{self.counter}"
        self.accounts.append(
            {
                "id": account_id,
                "label": label,
                "cookies": dict(cookies),
                "expires": dict(expires or {}),
                "ok": None,
                "essential_ok": bool(cookies.get("hatch_sess")),
                "expires_at": 1900000000,
            }
        )
        return {
            "added": [
                {
                    "id": account_id,
                    "label": label,
                    "cookie_count": len(cookies),
                    "expires_at": 1900000000,
                }
            ],
            "warning": "",
        }

    async def update_account_cookies(self, account_id: str, *, cookies: dict, expires: dict) -> dict:
        for account in self.accounts:
            if account["id"] == account_id:
                account["cookies"] = dict(cookies)
                account["expires"] = dict(expires or {})
                return {"ok": True, "id": account_id, "cookie_count": len(cookies)}
        raise AssertionError(f"unknown account {account_id}")


def make_settings(tmp_path: Path, **overrides: str) -> Settings:
    env = {
        "TELEGRAM_BOT_TOKEN": "123:token",
        "MUSE_API_BASE": "http://muse2api:10625/v1",
        "MUSE_API_KEY": "m2a_test",
        "BOT_DATA_DIR": str(tmp_path / "data"),
        "COOKIE_DIR": str(tmp_path / "cookies"),
        "COOKIE_SCAN_INTERVAL_SECONDS": "0",
    }
    env.update(overrides)
    return Settings.from_env(env)


async def make_service(tmp_path: Path) -> tuple[CookieImportService, FakeMuseClient, Database]:
    db = Database(tmp_path / "bot.sqlite3")
    await db.initialize()
    client = FakeMuseClient()
    service = CookieImportService(make_settings(tmp_path), db, client)  # type: ignore[arg-type]
    return service, client, db


def test_parse_cookie_string_and_label() -> None:
    accounts = parse_cookie_payload(
        "# label: main\nhatch_sess=sess; hatch_vml=vml",
        default_label="fallback",
    )
    assert len(accounts) == 1
    assert accounts[0].label == "main"
    assert accounts[0].cookies == {"hatch_sess": "sess", "hatch_vml": "vml"}


def test_parse_set_cookie_lines_filters_attributes() -> None:
    text = (
        "Set-Cookie: hatch_sess=sess; Path=/; Domain=.muse.ai; Secure; HttpOnly\n"
        "Set-Cookie: hatch_vml=vml; Path=/; Max-Age=86400; SameSite=Lax"
    )
    assert parse_cookie_pairs(text) == {"hatch_sess": "sess", "hatch_vml": "vml"}


def test_parse_exporter_json_keeps_expiries() -> None:
    payload = {
        "site": "muse.ai",
        "exported_at": "2026-12-22T15:00:00.000Z",
        "cookie_header": "hatch_sess=sess; hatch_vml=vml",
        "cookies": [
            {"name": "hatch_sess", "value": "sess", "expires": 1900000000},
            {"name": "hatch_vml", "value": "vml", "expires": 1900000001},
        ],
    }
    accounts = parse_cookie_payload(json.dumps(payload), default_label="from-file")
    assert len(accounts) == 1
    assert accounts[0].label == "from-file"
    assert accounts[0].cookies == {"hatch_sess": "sess", "hatch_vml": "vml"}
    assert accounts[0].expires == {"hatch_sess": 1900000000, "hatch_vml": 1900000001}


def test_parse_flat_json_and_batch() -> None:
    flat = parse_cookie_payload('{"hatch_sess":"sess"}', default_label="x")
    assert flat[0].cookies == {"hatch_sess": "sess"}

    batch = parse_cookie_payload(
        "main | hatch_sess=one\nsecond | hatch_sess=two",
        default_label="fallback",
    )
    assert [account.label for account in batch] == ["main", "second"]
    assert batch[1].cookies == {"hatch_sess": "two"}


def test_cookie_detection_and_hash() -> None:
    assert looks_like_cookie_text("hatch_sess=abc; hatch_vml=def")
    assert looks_like_cookie_text('{"cookies":[{"name":"hatch_sess","value":"abc"}]}')
    assert not looks_like_cookie_text("请帮我画一只猫")
    assert looks_like_cookie_document("muse-cookies.txt")
    assert looks_like_cookie_document("muse-cookies.JSON")
    assert not looks_like_cookie_document("reference.pdf")
    assert cookie_hash({"hatch_vml": "b", "hatch_sess": "a"}) == cookie_hash({"hatch_sess": "a", "hatch_vml": "b"})
    assert sanitize_label("  muse\n main  ") == "muse main"


@pytest.mark.asyncio
async def test_handler_filters_and_outcome_text() -> None:
    from types import SimpleNamespace

    assert await CookieTextFilter()(SimpleNamespace(text="hatch_sess=abc"))
    assert not await CookieTextFilter()(SimpleNamespace(text="hello"))
    assert await CookieDocumentFilter()(SimpleNamespace(document=SimpleNamespace(file_name="cookies.txt")))
    assert not await CookieDocumentFilter()(SimpleNamespace(document=SimpleNamespace(file_name="reference.pdf")))

    text = _format_outcomes([ImportOutcome("added", "main", "acc1", 2)])
    assert "已导入" in text
    assert "acc1" in text
    assert "main" in text

    skipped = _format_outcomes([ImportOutcome("skipped", "bad", message="缺少核心 Cookie hatch_sess")])
    assert "缺少核心" in skipped


@pytest.mark.asyncio
async def test_service_uses_real_admin_client_payloads(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    db = Database(tmp_path / "bot.sqlite3")
    await db.initialize()
    accounts: list[dict] = []
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path == "/admin/accounts":
            return httpx.Response(200, json={"accounts": accounts})
        if request.method == "POST" and request.url.path == "/admin/accounts":
            payload = json.loads(request.content)
            account = {"id": "acc-http", "label": payload["label"]}
            accounts.append(account)
            return httpx.Response(200, json={"added": [account], "warning": ""})
        if request.method == "POST" and request.url.path == "/admin/accounts/acc-http/cookies":
            payload = json.loads(request.content)
            assert payload["cookies"]["hatch_sess"] == "sess2"
            return httpx.Response(200, json={"ok": True, "id": "acc-http", "cookie_count": 2})
        return httpx.Response(404, json={"detail": "missing"})

    client = MuseClient(
        settings.muse_api_base,
        "m2a_test",
        transport=httpx.MockTransport(handler),
        retry_backoff_seconds=0,
    )
    service = CookieImportService(settings, db, client)
    try:
        first = await service.import_text(
            "hatch_sess=sess; hatch_vml=vml",
            default_label="main",
        )
        assert first[0].action == "added"
        assert first[0].account_id == "acc-http"

        second = await service.import_text(
            "hatch_sess=sess; hatch_vml=vml",
            default_label="main",
        )
        assert second[0].action == "unchanged"

        third = await service.import_text(
            "hatch_sess=sess2; hatch_vml=vml",
            default_label="main",
        )
        assert third[0].action == "updated"
        assert seen == [
            ("GET", "/admin/accounts"),
            ("POST", "/admin/accounts"),
            ("GET", "/admin/accounts"),
            ("GET", "/admin/accounts"),
            ("POST", "/admin/accounts/acc-http/cookies"),
        ]
    finally:
        await client.close()
        await db.close()


@pytest.mark.asyncio
async def test_folder_scan_adds_skips_and_updates(tmp_path: Path) -> None:
    service, client, db = await make_service(tmp_path)
    folder = tmp_path / "cookies"
    folder.mkdir()
    (folder / "main.txt").write_text("hatch_sess=s1; hatch_vml=v1", encoding="utf-8")
    (folder / "other.json").write_text(
        json.dumps(
            {
                "site": "muse.ai",
                "cookie_header": "hatch_sess=s2; hatch_vml=v2",
                "cookies": [
                    {"name": "hatch_sess", "value": "s2", "expires": 1900000000},
                    {"name": "hatch_vml", "value": "v2", "expires": 1900000001},
                ],
            }
        ),
        encoding="utf-8",
    )

    first = await service.scan_folder()
    assert first.files == 2
    assert first.accounts == 2
    assert first.added == 2
    assert first.errors == []
    assert {account["label"] for account in client.accounts} == {"main", "other"}

    second = await service.scan_folder()
    assert second.added == 0
    assert second.unchanged == 2

    (folder / "main.txt").write_text("hatch_sess=s1-new; hatch_vml=v1", encoding="utf-8")
    third = await service.scan_folder()
    assert third.updated == 1
    assert third.unchanged == 1
    main = next(account for account in client.accounts if account["label"] == "main")
    assert main["cookies"]["hatch_sess"] == "s1-new"

    records = await db.list_cookie_imports()
    assert len(records) == 2
    await db.close()


@pytest.mark.asyncio
async def test_folder_scan_reports_missing_core_cookie(tmp_path: Path) -> None:
    service, client, db = await make_service(tmp_path)
    folder = tmp_path / "cookies"
    folder.mkdir()
    (folder / "bad.txt").write_text("hatch_vml=v1", encoding="utf-8")

    summary = await service.scan_folder()
    assert summary.added == 0
    assert summary.skipped == 1
    assert summary.errors
    assert "hatch_sess" in summary.errors[0]
    assert client.accounts == []
    await db.close()


@pytest.mark.asyncio
async def test_telegram_import_is_idempotent_by_label(tmp_path: Path) -> None:
    service, client, db = await make_service(tmp_path)

    first = await service.import_text(
        "hatch_sess=s1; hatch_vml=v1",
        default_label="tg-42",
    )
    assert first[0].action == "added"
    assert first[0].account_id == "acc1"

    second = await service.import_text(
        "hatch_sess=s1; hatch_vml=v1",
        default_label="tg-42",
    )
    assert second[0].action == "unchanged"

    third = await service.import_text(
        "hatch_sess=s2; hatch_vml=v1",
        default_label="tg-42",
    )
    assert third[0].action == "updated"
    assert len(client.accounts) == 1
    assert client.accounts[0]["cookies"]["hatch_sess"] == "s2"
    await db.close()


@pytest.mark.asyncio
async def test_telegram_document_uses_caption_label(tmp_path: Path) -> None:
    service, client, db = await make_service(tmp_path)
    data = json.dumps(
        {
            "cookie_header": "hatch_sess=s1; hatch_vml=v1",
            "cookies": [{"name": "hatch_sess", "value": "s1", "expires": 1900000000}],
        }
    ).encode("utf-8")

    outcomes = await service.import_document(data, file_name="muse-cookies.json", caption="my-label")
    assert outcomes[0].action == "added"
    assert client.accounts[0]["label"] == "my-label"
    await db.close()


@pytest.mark.asyncio
async def test_batch_import_creates_multiple_accounts(tmp_path: Path) -> None:
    service, client, db = await make_service(tmp_path)
    outcomes = await service.import_text(
        "first | hatch_sess=one\nsecond | hatch_sess=two",
        default_label="tg-42",
    )
    assert [outcome.label for outcome in outcomes] == ["first", "second"]
    assert len(client.accounts) == 2
    await db.close()


class LiveTestClient(FakeMuseClient):
    def __init__(self, plan: dict[str, dict | Exception]) -> None:
        super().__init__()
        self.plan = plan
        self.tested: list[str] = []
        self.enabled_calls: list[tuple[str, bool]] = []

    async def test_account(self, account_id: str, *, timeout: float = 300.0) -> dict:
        self.tested.append(account_id)
        outcome = self.plan.get(account_id, {"ok": True, "category": "valid", "message": "会话有效"})
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def set_account_enabled(self, account_id: str, enabled: bool) -> dict:
        self.enabled_calls.append((account_id, enabled))
        for acc in self.accounts:
            if acc["id"] == account_id:
                acc["enabled"] = enabled
        return {"ok": True}


async def make_live_service(tmp_path: Path, plan: dict, **settings_overrides):
    from muse2api_bot.cookie_import import CookieImportService

    db = Database(tmp_path / "live.sqlite3")
    await db.initialize()
    client = LiveTestClient(plan)
    service = CookieImportService(make_settings(tmp_path, **settings_overrides), db, client)  # type: ignore[arg-type]
    return service, client, db


@pytest.mark.asyncio
async def test_live_test_classifies_valid_invalid_unconfirmed(tmp_path: Path) -> None:
    from muse2api_bot.muse_client import MuseAPIError

    service, client, db = await make_live_service(
        tmp_path,
        {
            "a_valid": {"ok": True, "category": "valid", "message": "会话有效"},
            "a_bad": {"ok": False, "category": "invalid", "message": "会话已过期"},
            "a_timeout": {"ok": False, "category": "unconfirmed", "message": "网络超时"},
            "a_apierr": MuseAPIError("boom", status_code=504),
        },
    )
    for aid, label in (("a_valid", "good"), ("a_bad", "bad"), ("a_timeout", "slow"), ("a_apierr", "err")):
        client.accounts.append({"id": aid, "label": label, "cookie_count": 2, "enabled": True})

    results = await service.test_accounts()
    by_id = {r.account_id: r for r in results}
    assert by_id["a_valid"].status == "valid" and not by_id["a_valid"].disabled
    assert by_id["a_bad"].status == "invalid" and by_id["a_bad"].disabled
    assert by_id["a_timeout"].status == "unconfirmed" and not by_id["a_timeout"].disabled
    assert by_id["a_apierr"].status == "unconfirmed" and not by_id["a_apierr"].disabled
    assert ("a_bad", False) in client.enabled_calls
    assert ("a_timeout", False) not in client.enabled_calls
    assert ("a_apierr", False) not in client.enabled_calls
    await service.close()
    await db.close()


@pytest.mark.asyncio
async def test_disabled_account_reenabled_on_cookie_update(tmp_path: Path) -> None:
    service, client, db = await make_live_service(tmp_path, {})
    first = await service.import_text("hatch_sess=old", default_label="main")
    aid = first[0].account_id
    client.accounts[0]["enabled"] = False

    second = await service.import_text("hatch_sess=new", default_label="main")
    assert second[0].action == "updated"
    assert ("acc1", True) in client.enabled_calls
    assert client.accounts[0]["enabled"] is True
    assert aid == "acc1"
    await service.close()
    await db.close()


@pytest.mark.asyncio
async def test_queue_test_dedupes_and_ignores_unchanged(tmp_path: Path) -> None:
    import asyncio

    service, client, db = await make_live_service(tmp_path, {})
    outcomes = await service.import_text("hatch_sess=v1", default_label="main")
    unchanged = await service.import_text("hatch_sess=v1", default_label="main")
    assert unchanged[0].action == "unchanged"
    assert service.queue_test(unchanged) == 0
    assert service.queue_test(outcomes) == 1
    assert service.queue_test(outcomes) == 0  # already queued

    notified = []

    async def notify(results):
        notified.extend(results)

    service.queue_test([])  # noop
    # Run with notify through a fresh account to verify callback delivery.
    added2 = await service.import_text("label2 | hatch_sess=v2", default_label="main", label_override="second")
    assert service.queue_test(added2, notify=notify) == 1
    await asyncio.gather(*service._test_tasks)
    assert notified and notified[0].status == "valid"
    assert client.tested
    await service.close()
    await db.close()


@pytest.mark.asyncio
async def test_folder_deleted_cookie_not_resurrected_until_changed(tmp_path: Path) -> None:
    service, client, db = await make_live_service(tmp_path, {})
    folder = service.settings.cookie_dir
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / "main.txt"
    f.write_text("hatch_sess=dead1; hatch_vml=v1", encoding="utf-8")

    s1 = await service.scan_folder()
    assert s1.added == 1 and len(client.accounts) == 1
    aid = client.accounts[0]["id"]

    # User deletes the account via Bot; simulate removal from pool + tombstone.
    client.accounts.clear()
    await db.mark_cookie_import_deleted(aid)

    # Unchanged file in folder must NOT be re-imported on periodic scan.
    s2 = await service.scan_folder()
    assert s2.added == 0 and len(client.accounts) == 0

    # Updating the file content imports fresh cookies again.
    f.write_text("hatch_sess=dead2; hatch_vml=v2", encoding="utf-8")
    s3 = await service.scan_folder()
    assert s3.added == 1 and len(client.accounts) == 1
    assert client.accounts[0]["cookies"]["hatch_sess"] == "dead2"
    await service.close()
    await db.close()


@pytest.mark.asyncio
async def test_cookies_test_command_reports_valid_and_invalid(tmp_path: Path, monkeypatch) -> None:
    from datetime import datetime
    from types import SimpleNamespace

    from aiogram.types import Chat, Message, User

    from muse2api_bot.handlers.cookie import build_cookie_router

    settings = make_settings(
        tmp_path,
        ALLOWED_USER_IDS="1",
        COOKIE_ADMIN_USER_IDS="1",
        COOKIE_TEST_ON_IMPORT="false",
    )
    service, client, db = await make_live_service(
        tmp_path,
        {
            "a_good": {"ok": True, "category": "valid", "message": "会话有效"},
            "a_bad": {"ok": False, "category": "invalid", "message": "hatch_sess 已失效"},
        },
    )
    client.accounts.extend(
        [
            {"id": "a_good", "label": "good", "cookie_count": 2, "enabled": True},
            {"id": "a_bad", "label": "bad", "cookie_count": 2, "enabled": True},
        ]
    )

    class Progress:
        def __init__(self):
            self.edits: list[str] = []

        async def edit_text(self, text, **kwargs):
            self.edits.append(text)
            return True

    progress = Progress()
    sent: list[str] = []

    async def fake_answer(self: Message, text: str, **kwargs):
        sent.append(text)
        return progress

    monkeypatch.setattr(Message, "answer", fake_answer)
    message = Message.model_construct(
        message_id=10,
        date=datetime(2026, 1, 1),
        chat=Chat(id=1, type="private"),
        from_user=User(id=1, is_bot=False, first_name="admin"),
        text="/cookies test",
    )
    router = build_cookie_router(settings, db, client, service)
    await router.propagate_event("message", message, bot=SimpleNamespace())

    assert client.tested == ["a_good", "a_bad"]
    final_text = progress.edits[-1]
    assert "✅ good：会话有效" in final_text
    assert "❌ bad：Cookie 已失效（已自动停用" in final_text
    await service.close()
    await db.close()
