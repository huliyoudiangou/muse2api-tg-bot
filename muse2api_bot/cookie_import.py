"""Parse and import muse.ai cookie exports into the Muse2API account pool.

The bot does not keep Muse cookies itself.  It accepts cookie strings/JSON from
a drop folder or Telegram, then calls the same ``/admin/accounts`` endpoints the
admin panel uses.  Cookies are never logged.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Settings
from .db import Database
from .muse_client import MuseAPIError, MuseClient

logger = logging.getLogger(__name__)

ESSENTIAL_COOKIE = "hatch_sess"
COOKIE_FILE_SUFFIXES = {".txt", ".json", ".cookie"}
FOLDER_SOURCE = "folder"
TELEGRAM_SOURCE = "telegram"
MAX_LABEL_CHARS = 80

_COOKIE_ATTRIBUTES = {
    "path",
    "domain",
    "expires",
    "max-age",
    "samesite",
    "secure",
    "httponly",
    "priority",
    "partitioned",
}
_LABEL_LINE = re.compile(r"^\s*#\s*label(?:\s*[:：]\s*|\s+)(.+)$", re.IGNORECASE)
_SET_COOKIE_PREFIX = re.compile(r"^set-cookie:\s*", re.IGNORECASE)
_COOKIE_HEADER_PREFIX = re.compile(r"^cookie:\s*", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class CookieAccount:
    label: str
    cookies: dict[str, str]
    expires: dict[str, int] = field(default_factory=dict)


@dataclass(slots=True)
class ImportOutcome:
    action: str
    label: str
    account_id: str = ""
    cookie_count: int = 0
    message: str = ""
    warning: str = ""


@dataclass(slots=True)
class DuplicateGroup:
    reason: str
    keep: dict[str, Any]
    remove: list[dict[str, Any]]


def account_expiry_ts(account: Mapping[str, Any]) -> int:
    """Session expiry (`sess_expires_at`) preferred, falling back to `expires_at`."""
    for key in ("sess_expires_at", "expires_at"):
        value = account.get(key)
        try:
            if value is not None and int(value) > 0:
                return int(value)
        except (TypeError, ValueError):
            continue
    return 0


def find_duplicate_groups(accounts: list[dict[str, Any]]) -> list[DuplicateGroup]:
    """Group accounts sharing an identical `sess_hash` (same 30-day `hatch_sess`).

    Deliberately does NOT merge accounts that merely share a browser cookie jar
    (same browser logged into two different Muse accounts would share device
    cookies but have different `hatch_sess` tokens).
    """
    by_hash: dict[str, list[dict[str, Any]]] = {}
    for account in accounts:
        fingerprint = str(account.get("sess_hash") or "")
        if fingerprint:
            by_hash.setdefault(fingerprint, []).append(account)

    groups: list[DuplicateGroup] = []
    for items in by_hash.values():
        if len(items) < 2:
            continue
        ordered = sorted(
            items,
            key=lambda a: (
                account_expiry_ts(a),
                1 if a.get("ok") is True else 0,
                1 if a.get("enabled", True) else 0,
            ),
            reverse=True,
        )
        groups.append(DuplicateGroup(reason="hatch_sess 会话令牌相同", keep=ordered[0], remove=ordered[1:]))
    return groups


@dataclass(slots=True)
class CookieTestResult:
    label: str
    account_id: str
    status: str  # valid | invalid | unconfirmed
    message: str = ""
    disabled: bool = False


TestProgressCallback = Callable[[list[CookieTestResult], int], Awaitable[None]]
TestNotifyCallback = Callable[[list[CookieTestResult]], Awaitable[None]]


@dataclass(slots=True)
class ScanSummary:
    folder: str
    files: int = 0
    accounts: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    outcomes: list[ImportOutcome] = field(default_factory=list)


def sanitize_label(value: object) -> str:
    text = " ".join(str(value or "").split())
    text = "".join(char for char in text if char.isprintable())
    return text[:MAX_LABEL_CHARS].strip()


def decode_cookie_bytes(data: bytes) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def looks_like_cookie_text(text: str) -> bool:
    if not text:
        return False
    if "hatch_sess=" in text:
        return True
    stripped = text.lstrip()
    return stripped.startswith(("{", "[")) and '"hatch_sess"' in text


def looks_like_cookie_document(file_name: str | None) -> bool:
    return Path(file_name or "").suffix.lower() in COOKIE_FILE_SUFFIXES


def parse_cookie_pairs(text: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for raw_line in (text or "").splitlines() or [text]:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        line = _SET_COOKIE_PREFIX.sub("", line)
        line = _COOKIE_HEADER_PREFIX.sub("", line)
        for part in line.split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            name, value = part.split("=", 1)
            name = name.strip()
            value = value.strip()
            if not name or name.lower() in _COOKIE_ATTRIBUTES:
                continue
            cookies[name] = value
    return cookies


def _expires_from_mapping(value: object) -> dict[str, int]:
    if not isinstance(value, Mapping):
        return {}
    expires: dict[str, int] = {}
    for name, raw in value.items():
        try:
            timestamp = int(raw)
        except (TypeError, ValueError):
            continue
        if timestamp > 0:
            expires[str(name)] = timestamp
    return expires


def _json_accounts(text: str) -> list[CookieAccount] | None:
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return None

    if isinstance(payload, dict):
        expires = _expires_from_mapping(payload.get("expires"))
        cookies: dict[str, str] = {}
        listed = payload.get("cookies")
        if isinstance(listed, list):
            for item in listed:
                if not isinstance(item, Mapping):
                    continue
                name = item.get("name")
                value = item.get("value")
                if not name or value is None:
                    continue
                cookies[str(name)] = str(value)
                raw_expiry = item.get("expires", item.get("expirationDate"))
                try:
                    timestamp = int(raw_expiry) if raw_expiry is not None else 0
                except (TypeError, ValueError):
                    timestamp = 0
                if timestamp > 0:
                    expires[str(name)] = timestamp
        elif isinstance(listed, Mapping):
            cookies = {str(name): str(value) for name, value in listed.items()}

        if not cookies and isinstance(payload.get("cookie_header"), str):
            cookies = parse_cookie_pairs(payload["cookie_header"])

        if not cookies:
            reserved = {"site", "exported_at", "cookie_header", "cookies", "label", "expires"}
            if payload and not (set(payload) & reserved) and all(isinstance(value, str) for value in payload.values()):
                cookies = {str(name): str(value) for name, value in payload.items()}

        if cookies:
            label = sanitize_label(payload.get("label"))
            return [CookieAccount(label=label, cookies=cookies, expires=expires)]
        return None

    if isinstance(payload, list):
        accounts: list[CookieAccount] = []
        for item in payload:
            if isinstance(item, Mapping) and ("cookies" in item or "cookie_header" in item):
                nested = _json_accounts(json.dumps(item, ensure_ascii=False))
                if nested:
                    accounts.extend(nested)
        if accounts:
            return accounts

        cookies = {}
        expires = {}
        for item in payload:
            if not isinstance(item, Mapping):
                continue
            name = item.get("name")
            value = item.get("value")
            if not name or value is None:
                continue
            cookies[str(name)] = str(value)
            raw_expiry = item.get("expires", item.get("expirationDate"))
            try:
                timestamp = int(raw_expiry) if raw_expiry is not None else 0
            except (TypeError, ValueError):
                timestamp = 0
            if timestamp > 0:
                expires[str(name)] = timestamp
        if cookies:
            return [CookieAccount(label="", cookies=cookies, expires=expires)]
    return None


def _text_accounts(text: str, default_label: str) -> list[CookieAccount]:
    header_label = ""
    lines: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            if not header_label:
                match = _LABEL_LINE.match(line)
                if match:
                    header_label = sanitize_label(match.group(1))
            continue
        lines.append(line)

    batch_lines = [line for line in lines if "|" in line and "=" not in line.split("|", 1)[0]]
    if batch_lines:
        accounts: list[CookieAccount] = []
        for line in batch_lines:
            head, body = line.split("|", 1)
            cookies = parse_cookie_pairs(body)
            if not cookies:
                continue
            label = sanitize_label(head) or header_label or default_label
            accounts.append(CookieAccount(label=label, cookies=cookies))
        return accounts

    cookies = parse_cookie_pairs("\n".join(lines))
    if not cookies:
        return []
    return [CookieAccount(label=header_label or default_label, cookies=cookies)]


def parse_cookie_payload(text: str, *, default_label: str = "") -> list[CookieAccount]:
    cleaned = (text or "").strip().lstrip("\ufeff")
    if not cleaned:
        return []
    if cleaned.startswith(("{", "[")):
        parsed = _json_accounts(cleaned)
        if parsed is not None:
            return [
                CookieAccount(
                    label=account.label or default_label,
                    cookies=account.cookies,
                    expires=account.expires,
                )
                for account in parsed
            ]
    return _text_accounts(cleaned, default_label)


def parse_cookie_bytes(data: bytes, *, default_label: str = "") -> list[CookieAccount]:
    return parse_cookie_payload(decode_cookie_bytes(data), default_label=default_label)


def cookie_hash(cookies: Mapping[str, str]) -> str:
    canonical = "\n".join(f"{name}={value}" for name, value in sorted(cookies.items()))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class CookieImportService:
    """Import cookie payloads into Muse2API and track what was already imported."""

    def __init__(self, settings: Settings, db: Database, client: MuseClient) -> None:
        self.settings = settings
        self.db = db
        self.client = client
        self._lock = asyncio.Lock()
        self._test_lock = asyncio.Lock()
        self._test_tasks: set[asyncio.Task[None]] = set()
        self._queued_test_ids: set[str] = set()
        self._last_scan: ScanSummary | None = None

    async def close(self) -> None:
        tasks = list(self._test_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._test_tasks.clear()
        self._queued_test_ids.clear()

    @property
    def last_scan(self) -> ScanSummary | None:
        return self._last_scan

    def folder_files(self) -> list[Path]:
        folder = self.settings.cookie_dir
        files = [
            path
            for path in folder.iterdir()
            if path.is_file()
            and not path.is_symlink()
            and not path.name.startswith((".", "~$"))
            and path.suffix.lower() in COOKIE_FILE_SUFFIXES
        ]
        return sorted(files, key=lambda path: path.name.lower())

    async def scan_folder(self) -> ScanSummary:
        async with self._lock:
            summary = await self._scan_folder_locked()
            self._last_scan = summary
            return summary

    async def _scan_folder_locked(self) -> ScanSummary:
        folder = self.settings.cookie_dir
        summary = ScanSummary(folder=str(folder))
        if not folder.is_dir():
            summary.errors.append("Cookie 文件夹不存在")
            return summary
        try:
            files = self.folder_files()
        except OSError as exc:
            summary.errors.append(f"无法读取 Cookie 文件夹：{exc}")
            return summary

        summary.files = len(files)
        try:
            accounts_by_id, accounts_by_label = await self._account_maps()
        except MuseAPIError as exc:
            summary.errors.append(f"读取账号池失败：{exc.user_message()}")
            return summary

        seen_labels: dict[str, int] = {}
        for path in files:
            try:
                size = path.stat().st_size
            except OSError as exc:
                summary.errors.append(f"{path.name}：{exc}")
                continue
            if size > self.settings.cookie_max_file_bytes:
                summary.errors.append(f"{path.name}：文件超过 {self.settings.cookie_max_file_kb} KB，已跳过")
                continue
            try:
                data = await asyncio.to_thread(path.read_bytes)
            except OSError as exc:
                summary.errors.append(f"{path.name}：{exc}")
                continue

            accounts = parse_cookie_bytes(data, default_label=sanitize_label(path.stem))
            if not accounts:
                summary.errors.append(f"{path.name}：没有解析到 Cookie")
                continue

            for account in accounts:
                summary.accounts += 1
                label = self._unique_label(account.label or path.stem, seen_labels)
                try:
                    outcome = await self._import_account(
                        account,
                        label,
                        FOLDER_SOURCE,
                        accounts_by_id,
                        accounts_by_label,
                    )
                except MuseAPIError as exc:
                    summary.skipped += 1
                    summary.errors.append(f"{path.name} / {label}：{exc.user_message()}")
                    continue
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Cookie folder import failed for %s", path.name)
                    summary.skipped += 1
                    summary.errors.append(f"{path.name} / {label}：{exc}")
                    continue
                summary.outcomes.append(outcome)
                if outcome.action == "added":
                    summary.added += 1
                elif outcome.action == "updated":
                    summary.updated += 1
                elif outcome.action == "unchanged":
                    summary.unchanged += 1
                else:
                    summary.skipped += 1
                    summary.errors.append(f"{path.name} / {label}：{outcome.message or '未导入'}")

        if summary.added or summary.updated:
            logger.info(
                "Cookie folder scan: %s file(s), %s added, %s updated, %s unchanged, %s skipped",
                summary.files,
                summary.added,
                summary.updated,
                summary.unchanged,
                summary.skipped,
            )
        return summary

    async def import_text(
        self,
        text: str,
        *,
        default_label: str,
        source: str = TELEGRAM_SOURCE,
        label_override: str = "",
    ) -> list[ImportOutcome]:
        accounts = parse_cookie_payload(text, default_label=default_label)
        return await self._import_accounts(
            accounts,
            source=source,
            default_label=default_label,
            label_override=label_override,
        )

    async def import_document(
        self,
        data: bytes,
        *,
        file_name: str,
        caption: str = "",
    ) -> list[ImportOutcome]:
        default_label = sanitize_label(caption) or sanitize_label(Path(file_name).stem) or "cookie"
        accounts = parse_cookie_bytes(data, default_label=default_label)
        return await self._import_accounts(
            accounts,
            source=TELEGRAM_SOURCE,
            default_label=default_label,
        )

    async def _import_accounts(
        self,
        accounts: list[CookieAccount],
        *,
        source: str,
        default_label: str,
        label_override: str = "",
    ) -> list[ImportOutcome]:
        if not accounts:
            return []
        async with self._lock:
            try:
                accounts_by_id, accounts_by_label = await self._account_maps()
            except MuseAPIError as exc:
                return [
                    ImportOutcome(
                        action="skipped",
                        label=sanitize_label(label_override) or default_label,
                        message=exc.user_message(),
                    )
                ]

            outcomes: list[ImportOutcome] = []
            seen_labels: dict[str, int] = {}
            for account in accounts:
                base_label = account.label or label_override or default_label
                label = self._unique_label(base_label, seen_labels)
                try:
                    outcome = await self._import_account(
                        account,
                        label,
                        source,
                        accounts_by_id,
                        accounts_by_label,
                    )
                except MuseAPIError as exc:
                    outcomes.append(
                        ImportOutcome(
                            action="skipped",
                            label=label,
                            message=exc.user_message(),
                        )
                    )
                    continue
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Telegram cookie import failed for label %s", label)
                    outcomes.append(
                        ImportOutcome(
                            action="skipped",
                            label=label,
                            message=str(exc),
                        )
                    )
                    continue
                outcomes.append(outcome)
            return outcomes

    async def _account_maps(self) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        accounts = await self.client.list_accounts()
        by_id: dict[str, dict[str, Any]] = {}
        by_label: dict[str, dict[str, Any]] = {}
        for account in accounts:
            account_id = str(account.get("id") or "")
            if account_id:
                by_id[account_id] = account
            label = str(account.get("label") or "")
            if label and label not in by_label:
                by_label[label] = account
        return by_id, by_label

    async def _import_account(
        self,
        account: CookieAccount,
        label: str,
        source: str,
        accounts_by_id: dict[str, dict[str, Any]],
        accounts_by_label: dict[str, dict[str, Any]],
    ) -> ImportOutcome:
        cookies = {str(name): str(value) for name, value in account.cookies.items() if value}
        if not cookies:
            return ImportOutcome(action="skipped", label=label, message="没有解析到 Cookie")
        if not cookies.get(ESSENTIAL_COOKIE):
            return ImportOutcome(
                action="skipped",
                label=label,
                message=f"缺少核心 Cookie {ESSENTIAL_COOKIE}",
            )

        digest = cookie_hash(cookies)
        record = await self.db.get_cookie_import(source, label)
        if (
            record
            and not str(record.get("account_id") or "")
            and source == FOLDER_SOURCE
            and record.get("cookie_hash") == digest
        ):
            return ImportOutcome(
                action="skipped",
                label=label,
                message="账号已被手动删除，源文件未变化，不自动重新导入（修改文件内容或私聊重发可重新导入）",
            )
        existing = None
        if record:
            existing = accounts_by_id.get(str(record.get("account_id") or ""))
        if existing is None:
            existing = accounts_by_label.get(label)

        if existing is not None:
            account_id = str(existing.get("id") or "")
            if not account_id:
                raise MuseAPIError("Muse2API 账号缺少 ID")
            if record and str(record.get("account_id") or "") == account_id and record.get("cookie_hash") == digest:
                return ImportOutcome(
                    action="unchanged",
                    label=label,
                    account_id=account_id,
                    cookie_count=len(cookies),
                    message="Cookie 没有变化",
                )
            await self.client.update_account_cookies(
                account_id,
                cookies=cookies,
                expires=account.expires,
            )
            # A previously disabled (e.g. auth-failed) account gets a fresh chance
            # when new cookies are uploaded for it.
            if existing.get("enabled") is False:
                await self.client.set_account_enabled(account_id, True)
                existing = {**existing, "enabled": True, "ok": None}
            await self.db.upsert_cookie_import(
                source=source,
                label=label,
                account_id=account_id,
                cookie_hash=digest,
            )
            accounts_by_id[account_id] = existing
            accounts_by_label[label] = existing
            return ImportOutcome(
                action="updated",
                label=label,
                account_id=account_id,
                cookie_count=len(cookies),
                message="已更新现有账号",
            )

        result = await self.client.add_account(
            label=label,
            cookies=cookies,
            expires=account.expires,
        )
        added = result.get("added") if isinstance(result, dict) else None
        first = added[0] if isinstance(added, list) and added else None
        account_id = str(first.get("id") or "") if isinstance(first, dict) else ""
        if not account_id:
            raise MuseAPIError("Muse2API 导入账号未返回账号 ID", detail=str(result)[:500])
        await self.db.upsert_cookie_import(
            source=source,
            label=label,
            account_id=account_id,
            cookie_hash=digest,
        )
        created = {"id": account_id, "label": label}
        accounts_by_id[account_id] = created
        accounts_by_label[label] = created
        warning = str(result.get("warning") or "") if isinstance(result, dict) else ""
        return ImportOutcome(
            action="added",
            label=label,
            account_id=account_id,
            cookie_count=len(cookies),
            message="已导入新账号",
            warning=warning,
        )

    async def test_accounts(
        self,
        *,
        account_ids: list[str] | None = None,
        labels: list[str] | None = None,
        disable_invalid: bool | None = None,
        on_progress: TestProgressCallback | None = None,
    ) -> list[CookieTestResult]:
        """Live-test cookies against muse.ai via Muse2API, one browser session at a time.

        Only explicit auth failures are classified ``invalid`` and optionally
        disabled. Network/timeouts are ``unconfirmed`` and never disable a
        previously working account.
        """
        should_disable = self.settings.cookie_disable_invalid if disable_invalid is None else disable_invalid
        timeout = float(self.settings.cookie_test_timeout_seconds)
        async with self._test_lock:
            all_accounts = await self.client.list_accounts()
            wanted_ids = set(account_ids) if account_ids is not None else None
            wanted_labels = {label.lower() for label in labels} if labels is not None else None
            targets = []
            for acc in all_accounts:
                aid = str(acc.get("id") or "")
                label = sanitize_label(acc.get("label") or aid) or aid
                if wanted_ids is not None and aid not in wanted_ids:
                    continue
                if wanted_labels is not None and label.lower() not in wanted_labels:
                    continue
                if not aid or not acc.get("cookie_count", 1):
                    continue
                targets.append((aid, label))

            results: list[CookieTestResult] = []
            for aid, label in targets:
                try:
                    raw = await self.client.test_account(aid, timeout=timeout)
                except MuseAPIError as exc:
                    results.append(CookieTestResult(label, aid, "unconfirmed", exc.user_message()))
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Cookie live test failed unexpectedly for %s: %s", aid, type(exc).__name__)
                    results.append(CookieTestResult(label, aid, "unconfirmed", "测试请求异常（网络/超时），未判定失效"))
                else:
                    category = str(raw.get("category") or "")
                    if category not in {"valid", "invalid", "unconfirmed"}:
                        category = "valid" if raw.get("ok") is True else "unconfirmed"
                    message = str(raw.get("message") or "")
                    disabled = False
                    if category == "invalid" and should_disable:
                        try:
                            await self.client.set_account_enabled(aid, False)
                            disabled = True
                        except MuseAPIError as exc:
                            logger.warning("Could not disable invalid cookie account %s: %s", aid, exc)
                    results.append(CookieTestResult(label, aid, category, message, disabled))
                if on_progress is not None:
                    try:
                        await on_progress(list(results), len(targets))
                    except Exception:  # noqa: BLE001 - progress display is best effort
                        pass
            return results

    def queue_test(
        self,
        outcomes: list[ImportOutcome],
        *,
        notify: TestNotifyCallback | None = None,
    ) -> int:
        """Queue background validation for newly added/updated accounts (deduplicated).

        ``unchanged`` outcomes are deliberately excluded so periodic folder scans
        never re-test dead cookies every minute.
        """
        ids: list[str] = []
        for item in outcomes:
            if item.action not in {"added", "updated"} or not item.account_id:
                continue
            if item.account_id in self._queued_test_ids or item.account_id in ids:
                continue
            ids.append(item.account_id)
        if not ids:
            return 0
        self._queued_test_ids.update(ids)
        task = asyncio.create_task(self._run_queued_tests(ids, notify), name="cookie-auto-test")
        self._test_tasks.add(task)
        task.add_done_callback(self._test_tasks.discard)
        return len(ids)

    async def _run_queued_tests(self, ids: list[str], notify: TestNotifyCallback | None) -> None:
        try:
            results = await self.test_accounts(account_ids=ids)
            valid = sum(1 for r in results if r.status == "valid")
            invalid = sum(1 for r in results if r.status == "invalid")
            unconfirmed = sum(1 for r in results if r.status == "unconfirmed")
            logger.info(
                "Cookie live test finished: %s valid, %s invalid, %s unconfirmed",
                valid,
                invalid,
                unconfirmed,
            )
            if notify is not None and results:
                try:
                    await notify(results)
                except Exception:  # noqa: BLE001
                    logger.warning("Could not send cookie test notification", exc_info=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Cookie background live test failed: %s", exc)
        finally:
            for aid in ids:
                self._queued_test_ids.discard(aid)

    @staticmethod
    def _unique_label(value: str, seen: dict[str, int]) -> str:
        base = sanitize_label(value) or "cookie"
        count = seen.get(base, 0) + 1
        seen[base] = count
        if count == 1:
            return base
        suffix = f"-{count}"
        return base[: max(1, MAX_LABEL_CHARS - len(suffix))] + suffix

    async def run_periodic(self) -> None:
        interval = self.settings.cookie_scan_interval_seconds
        if interval <= 0:
            return
        while True:
            await asyncio.sleep(interval)
            try:
                summary = await self.scan_folder()
                if summary.added or summary.updated:
                    logger.info(
                        "Periodic cookie scan imported %s new and %s updated account(s)",
                        summary.added,
                        summary.updated,
                    )
                if summary.errors:
                    logger.warning(
                        "Periodic cookie scan reported %s issue(s): %s",
                        len(summary.errors),
                        "; ".join(summary.errors[:3]),
                    )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("Periodic cookie folder scan failed")
