"""Telegram-side cookie import: pasted headers, txt/json files and status."""

from __future__ import annotations

import logging
from datetime import datetime

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.types import Message

from ..config import Settings
from ..cookie_import import (
    CookieImportService,
    ImportOutcome,
    ScanSummary,
    looks_like_cookie_document,
    looks_like_cookie_text,
    sanitize_label,
)
from ..db import Database
from ..formatting import truncate
from ..muse_client import MuseAPIError, MuseClient

logger = logging.getLogger(__name__)

MAX_OUTCOMES = 10
MAX_ACCOUNTS = 15


class CookieTextFilter(BaseFilter):
    async def __call__(self, message: Message) -> bool:
        return bool(message.text and looks_like_cookie_text(message.text))


class CookieDocumentFilter(BaseFilter):
    async def __call__(self, message: Message) -> bool:
        return bool(message.document and looks_like_cookie_document(message.document.file_name))


def _format_timestamp(value: object) -> str:
    try:
        timestamp = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "未知"
    if timestamp <= 0:
        return "未知"
    try:
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return "未知"


def _format_outcomes(outcomes: list[ImportOutcome]) -> str:
    if not outcomes:
        return "❌ 没有解析到 Cookie。\n请发送 muse.ai 的 Cookie 字符串，或本扩展导出的 .txt / .json 文件。"

    added = sum(1 for outcome in outcomes if outcome.action == "added")
    updated = sum(1 for outcome in outcomes if outcome.action == "updated")
    unchanged = sum(1 for outcome in outcomes if outcome.action == "unchanged")
    skipped = sum(1 for outcome in outcomes if outcome.action == "skipped")

    if added or updated:
        header = "✅ Cookie 导入完成"
    elif unchanged and not skipped:
        header = "ℹ️ Cookie 已经导入过"
    else:
        header = "❌ Cookie 未导入"

    lines = [header]
    if len(outcomes) > 1:
        lines.append(f"新增 {added}，更新 {updated}，未变化 {unchanged}，跳过 {skipped}")
    lines.append("")

    for outcome in outcomes[:MAX_OUTCOMES]:
        if outcome.action == "added":
            lines.append(f"✅ {outcome.label}：已导入（账号 {outcome.account_id}，{outcome.cookie_count} 条 Cookie）")
        elif outcome.action == "updated":
            lines.append(f"♻️ {outcome.label}：已更新（账号 {outcome.account_id}，{outcome.cookie_count} 条 Cookie）")
        elif outcome.action == "unchanged":
            lines.append(f"ℹ️ {outcome.label}：已存在，Cookie 没有变化（账号 {outcome.account_id}）")
        else:
            detail = outcome.message or "未导入"
            lines.append(f"❌ {outcome.label}：{detail}")
        if outcome.warning:
            lines.append(f"⚠️ {outcome.warning}")

    if len(outcomes) > MAX_OUTCOMES:
        lines.append(f"… 还有 {len(outcomes) - MAX_OUTCOMES} 个结果")

    if added or updated:
        lines.append("")
        lines.append("可以直接尝试生成；若失败，请到管理面板测试账号。")
    return truncate("\n".join(lines), 4000)


def _format_scan_summary(summary: ScanSummary) -> str:
    lines = [
        "📁 Cookie 文件夹扫描完成",
        f"文件夹：{summary.folder}",
        f"文件：{summary.files} 个，账号：{summary.accounts} 个",
        f"新增：{summary.added}，更新：{summary.updated}，未变化：{summary.unchanged}，跳过：{summary.skipped}",
    ]
    if not summary.files:
        lines.append("")
        lines.append("文件夹里还没有 .txt / .json Cookie 文件。")
    if summary.errors:
        lines.append("")
        lines.append("⚠️ 问题：")
        for error in summary.errors[:10]:
            lines.append(f"• {error}")
        if len(summary.errors) > 10:
            lines.append(f"• 还有 {len(summary.errors) - 10} 条未显示")
    return truncate("\n".join(lines), 4000)


def build_cookie_router(
    settings: Settings,
    db: Database,
    client: MuseClient,
    importer: CookieImportService,
) -> Router:
    router = Router(name="cookie")

    async def _require_private(message: Message) -> bool:
        if message.chat.type != "private":
            await message.answer("Cookie 相关操作只支持私聊，请勿在群里发送 Cookie。")
            return False
        if not settings.allowed_user_ids:
            await message.answer("为安全起见，请先在 .env 设置 ALLOWED_USER_IDS，再使用 Cookie 导入。")
            return False
        user_id = message.from_user.id if message.from_user else None
        if user_id is not None and user_id not in settings.allowed_user_ids:
            await message.answer("⛔ 你不在 ALLOWED_USER_IDS 中，不能导入 Cookie。")
            return False
        return True

    async def _delete_cookie_message(message: Message) -> None:
        if not settings.cookie_delete_message:
            return
        try:
            await message.delete()
        except TelegramAPIError as exc:
            logger.debug("Could not delete cookie message: %s", exc)

    async def _reply_outcomes(message: Message, outcomes: list[ImportOutcome]) -> None:
        await message.answer(_format_outcomes(outcomes))
        if any(outcome.action in {"added", "updated", "unchanged"} for outcome in outcomes):
            await _delete_cookie_message(message)

    @router.message(Command("cookies", "cookie"))
    async def cookies_command(message: Message, command: CommandObject) -> None:
        if not await _require_private(message):
            return
        args = (command.args or "").strip().lower()
        if args in {"scan", "扫描", "重新扫描"}:
            await message.answer("⏳ 正在扫描 Cookie 文件夹…")
            try:
                summary = await importer.scan_folder()
            except Exception as exc:  # noqa: BLE001
                logger.exception("Manual cookie folder scan failed")
                await message.answer(f"❌ 扫描失败：{exc}")
                return
            await message.answer(_format_scan_summary(summary))
            return

        lines = [
            "🍪 Cookie 导入状态",
            f"文件夹：{settings.cookie_dir}",
            (
                f"定时扫描：{settings.cookie_scan_interval_seconds} 秒"
                if settings.cookie_scan_interval_seconds > 0
                else "定时扫描：关闭"
            ),
        ]
        try:
            file_count = f"{len(importer.folder_files())} 个"
        except OSError as exc:
            file_count = f"无法读取（{exc}）"
        lines.append(f"文件：{file_count}")
        last_scan = importer.last_scan
        if last_scan is not None:
            lines.append(
                f"上次扫描：新增 {last_scan.added}，更新 {last_scan.updated}，"
                f"未变化 {last_scan.unchanged}，跳过 {last_scan.skipped}"
            )
        try:
            records = await db.list_cookie_imports()
            lines.append(f"已记录导入：{len(records)} 个")
        except Exception:  # noqa: BLE001
            logger.exception("Could not read cookie import records")

        try:
            accounts = await client.list_accounts()
        except MuseAPIError as exc:
            lines.append(f"账号池：❌ {exc.user_message()}")
            await message.answer(truncate("\n".join(lines), 4000))
            return

        lines.append(f"账号池：{len(accounts)} 个")
        if accounts:
            lines.append("")
            for account in accounts[:MAX_ACCOUNTS]:
                label = sanitize_label(account.get("label") or account.get("id") or "?")
                account_id = str(account.get("id") or "?")
                ok = account.get("ok")
                if account.get("enabled") is False:
                    ok_text = "⛔ 已禁用"
                elif ok is True:
                    ok_text = "✅ 已测试通过"
                elif ok is False:
                    ok_text = "❌ 测试失败"
                else:
                    ok_text = "⏳ 未测试"
                essential = "核心齐全" if account.get("essential_ok") else "缺少核心 Cookie"
                expires = _format_timestamp(account.get("expires_at"))
                lines.append(f"• {label}（{account_id}）：{ok_text}，{essential}，有效期至 {expires}")
            if len(accounts) > MAX_ACCOUNTS:
                lines.append(f"… 还有 {len(accounts) - MAX_ACCOUNTS} 个账号")
        else:
            lines.append("还没有账号。把 Cookie 文件放进文件夹，或直接私聊发送 .txt / .json 文件 / Cookie 字符串。")

        lines.extend(
            [
                "",
                "操作：",
                "• 把 .txt / .json 放进文件夹后等待自动扫描",
                "• /cookies scan 立即扫描文件夹",
                "• 私聊发送文件或 Cookie 字符串可直接导入",
                "• 文件名（去掉扩展名）就是账号标签；同一个标签再次导入会更新同一个账号",
            ]
        )
        await message.answer(truncate("\n".join(lines), 4000))

    @router.message(CookieTextFilter())
    async def cookie_text_message(message: Message) -> None:
        if not await _require_private(message):
            return
        user_id = message.from_user.id if message.from_user else "unknown"
        try:
            outcomes = await importer.import_text(
                message.text or "",
                default_label=f"tg-{user_id}",
                source="telegram",
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Telegram cookie text import failed")
            await message.answer(f"❌ 导入失败：{exc}")
            return
        await _reply_outcomes(message, outcomes)

    @router.message(CookieDocumentFilter())
    async def cookie_document_message(message: Message, bot: Bot) -> None:
        if not await _require_private(message):
            return
        document = message.document
        if document is None:
            return
        limit = settings.cookie_max_file_bytes
        if document.file_size is not None and document.file_size > limit:
            await message.answer(
                f"❌ 文件太大（{document.file_size} 字节），Cookie 文件不能超过 {settings.cookie_max_file_kb} KB。"
            )
            return
        try:
            buffer = await bot.download(document)
        except TelegramAPIError as exc:
            logger.exception("Could not download cookie document")
            await message.answer(f"❌ 下载文件失败：{exc}")
            return
        data = buffer.read() if buffer is not None else b""
        if len(data) > limit:
            await message.answer(
                f"❌ 文件太大（{len(data)} 字节），Cookie 文件不能超过 {settings.cookie_max_file_kb} KB。"
            )
            return
        try:
            outcomes = await importer.import_document(
                data,
                file_name=document.file_name or "cookie.txt",
                caption=message.caption or "",
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Telegram cookie document import failed")
            await message.answer(f"❌ 导入失败：{exc}")
            return
        await _reply_outcomes(message, outcomes)

    return router
