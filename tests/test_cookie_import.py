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
        "MUSE_API_BASE": "http://muse2api:18610/v1",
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
