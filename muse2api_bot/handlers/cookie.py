"""Telegram-side cookie import: pasted headers, txt/json files and status."""

from __future__ import annotations

import logging
import secrets
import time
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..config import Settings
from ..cookie_import import (
    CookieImportService,
    CookieTestResult,
    DuplicateGroup,
    ImportOutcome,
    ScanSummary,
    account_expiry_ts,
    find_duplicate_groups,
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


def _format_test_results(results: list[CookieTestResult], total: int | None = None, *, final: bool = False) -> str:
    if not results and not final:
        return "🧪 正在准备会话测试…"
    valid = sum(1 for r in results if r.status == "valid")
    invalid = sum(1 for r in results if r.status == "invalid")
    unconfirmed = sum(1 for r in results if r.status == "unconfirmed")
    count_text = f"{len(results)}/{total}" if total is not None else str(len(results))
    lines = [
        ("🧪 Cookie 会话实测完成" if final else "🧪 Cookie 会话测试中") + f"（{count_text}）",
        f"✅ 有效 {valid}，❌ 失效 {invalid}" + (f"，⚠️ 未确认 {unconfirmed}" if unconfirmed else ""),
        "",
    ]
    for item in results[:MAX_ACCOUNTS]:
        reason = truncate(item.message, 100) if item.message else ""
        if item.status == "valid":
            lines.append(f"✅ {item.label}：会话有效，可正常使用")
        elif item.status == "invalid":
            suffix = "（已自动停用；发新 Cookie 更新会自动重新启用）" if item.disabled else "（未自动停用）"
            lines.append(f"❌ {item.label}：Cookie 已失效{suffix}")
        else:
            lines.append(f"⚠️ {item.label}：本次未确认（网络/超时，未按失效处理）")
        if reason and item.status != "valid":
            lines.append(f"   原因：{reason}")
    if len(results) > MAX_ACCOUNTS:
        lines.append(f"… 还有 {len(results) - MAX_ACCOUNTS} 个结果")
    if not final:
        lines.append("\n测试串行进行，每个账号约 10–40 秒…")
    return truncate("\n".join(lines), 3900)


def _is_invalid_account(account: dict) -> bool:
    """Only explicitly failed sessions count as invalid for cleanup."""
    return account.get("ok") is False


def _account_status_text(account: dict) -> str:
    ok = account.get("ok")
    if ok is False:
        return "❌ 已确认失效" + ("（已停用）" if account.get("enabled") is False else "")
    if account.get("enabled") is False:
        return "⛔ 已禁用"
    if ok is True:
        return "✅ 已测试通过"
    return "⏳ 未确认/未测试"


def _account_brief(account: dict) -> str:
    label = sanitize_label(account.get("label") or account.get("id") or "?")
    account_id = str(account.get("id") or "?")
    count = account.get("cookie_count", "?")
    return f"{label}（ID: {account_id}，Cookie {count} 条，{_account_status_text(account)}）"


def _dup_expiry_text(account: dict) -> str:
    ts = account_expiry_ts(account)
    stamp = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "未知"
    return f"有效期至 {stamp}"


def _dedup_text(groups: list[DuplicateGroup]) -> str:
    total_remove = sum(len(g.remove) for g in groups)
    lines = [
        "🔍 二次确认：重复 Cookie 账号清理",
        "",
        f"发现 {len(groups)} 组重复账号（依据：hatch_sess 会话令牌相同），共 {total_remove} 个待删除。",
        "保留规则：每组保留有效期最长的账号（相同则优先保留已测试通过、已启用的）。",
        "",
    ]
    for idx, group in enumerate(groups[:12], start=1):
        keep = group.keep
        keep_label = sanitize_label(keep.get("label") or keep.get("id") or "?")
        keep_id = str(keep.get("id") or "?")
        lines.append(f"第 {idx} 组（{group.reason}）：")
        lines.append(f"  ✅ 保留：{keep_label}（ID: {keep_id}，{_dup_expiry_text(keep)}）")
        lines.append("  🗑 待删除：")
        for item in group.remove[:10]:
            ilabel = sanitize_label(item.get("label") or item.get("id") or "?")
            iid = str(item.get("id") or "?")
            lines.append(f"     - {ilabel}（ID: {iid}，{_dup_expiry_text(item)}）")
        lines.append("")
    if len(groups) > 12:
        lines.append(f"… 另有 {len(groups) - 12} 组，点确认将全部按上述规则处理。\n")
    lines.append("只删除标为【🗑 待删除】的账号，保留的账号不会被删。宿主机源文件不删除。")
    return truncate("\n".join(lines), 3900)


def _empty_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[])


def _confirm_text(targets: list[dict]) -> str:
    lines = [
        "⚠️ 二次确认：删除 Cookie 账号",
        "",
        f"以下 {len(targets)} 个账号将从 Muse2API 账号池中永久删除：",
        "",
    ]
    for account in targets[:20]:
        lines.append(f"• {_account_brief(account)}")
    if len(targets) > 20:
        lines.append(f"… 另有 {len(targets) - 20} 个")
    lines.extend(
        [
            "",
            "说明：",
            "• 只会删除上面列出的这些账号，不影响其他正常账号。",
            "• 不会删除宿主机 Cookie 文件夹里的源文件；文件夹内未变化的已删文件不会自动重导。",
            "• 如要重新导入，请修改源文件内容或私聊重发 Cookie。",
            "",
            "确认删除请点击【✅ 确认删除】按钮，否则点【❌ 取消】。",
        ]
    )
    return truncate("\n".join(lines), 3900)


def _make_test_notifier(bot: Bot, chat_id: int):
    async def _notify(results: list[CookieTestResult]) -> None:
        await bot.send_message(chat_id=chat_id, text=_format_test_results(results, final=True))

    return _notify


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
    pending_selections: dict[str, tuple[float, list[str]]] = {}
    pending_ttl = 600

    def _store_selection(ids: list[str]) -> str:
        now = time.time()
        for key in [k for k, (ts, _) in pending_selections.items() if now - ts > pending_ttl]:
            pending_selections.pop(key, None)
        token = secrets.token_hex(4)
        pending_selections[token] = (now, list(dict.fromkeys(ids)))
        return token

    def _get_selection(token: str, *, pop: bool = False) -> list[str] | None:
        entry = pending_selections.pop(token, None) if pop else pending_selections.get(token)
        if not entry:
            return None
        ts, ids = entry
        if time.time() - ts > pending_ttl:
            return None
        return list(ids)

    def _confirm_kb(token: str) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="✅ 确认删除", callback_data=f"ck:c:{token}")],
                [InlineKeyboardButton(text="❌ 取消", callback_data=f"ck:x:{token}")],
            ]
        )

    def _status_kb(accounts: list[dict]) -> InlineKeyboardMarkup | None:
        invalid = [a for a in accounts if _is_invalid_account(a)][:10]
        rows: list[list[InlineKeyboardButton]] = [
            [InlineKeyboardButton(text="🔍 Cookie 查重（保留有效期最长）", callback_data="ck:dup")]
        ]
        if invalid:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🗑 清理全部失效 Cookie（{len(invalid)} 个）",
                        callback_data="ck:p:curinvalid",
                    )
                ]
            )
        for account in invalid:
            aid = str(account.get("id") or "")
            label = sanitize_label(account.get("label") or aid)[:18]
            if aid:
                rows.append(
                    [
                        InlineKeyboardButton(
                            text=f"🗑 删除失效：{label} ({aid[:6]})",
                            callback_data=f"ck:one:{aid}",
                        )
                    ]
                )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    async def _require_private(message: Message) -> bool:
        if message.chat.type != "private":
            await message.answer("Cookie 相关操作只支持私聊，请勿在群里发送 Cookie。")
            return False
        if not settings.cookie_import_enabled:
            await message.answer("未启用 Telegram 账号管理。请由部署者配置 COOKIE_ADMIN_USER_IDS。")
            return False
        user_id = message.from_user.id if message.from_user else None
        if not settings.is_cookie_admin(user_id):
            await message.answer("⛔ 你不在 Cookie 管理员名单中，不能导入或查看 Cookie 状态。")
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
    async def cookies_command(message: Message, command: CommandObject, bot: Bot) -> None:
        if not await _require_private(message):
            return
        raw_args = (command.args or "").strip()
        args = raw_args.lower()
        first_token = args.split(None, 1)[0] if args else ""
        if first_token in {"test", "check", "测试", "检测"}:
            label_arg = sanitize_label(raw_args.split(None, 1)[1]) if len(raw_args.split(None, 1)) > 1 else ""
            try:
                accounts = await client.list_accounts()
            except MuseAPIError as exc:
                await message.answer(f"❌ 读取账号池失败：{exc.user_message()}")
                return
            targets = [
                acc for acc in accounts if not label_arg or str(acc.get("label") or "").lower() == label_arg.lower()
            ]
            if not targets:
                hint = f"标签「{label_arg}」" if label_arg else "当前账号池"
                await message.answer(f"没有找到{hint}下可测试的账号。")
                return
            progress_msg = await message.answer(f"🧪 开始测试 {len(targets)} 个账号会话…")

            async def _progress(results: list[CookieTestResult], total: int) -> None:
                try:
                    await progress_msg.edit_text(_format_test_results(results, total))
                except TelegramAPIError:
                    pass

            results = await importer.test_accounts(
                account_ids=[str(acc.get("id") or "") for acc in targets],
                on_progress=_progress,
            )
            failed_ids = [r.account_id for r in results if r.status == "invalid"]
            result_kb = None
            if failed_ids:
                result_kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text=f"🗑 清理本次失效的 Cookie（{len(failed_ids)} 个）",
                                callback_data=f"ck:p:{_store_selection(failed_ids)}",
                            )
                        ]
                    ]
                )
            try:
                await progress_msg.edit_text(
                    _format_test_results(results, len(targets), final=True),
                    reply_markup=result_kb or _empty_kb(),
                )
            except TelegramAPIError:
                await message.answer(_format_test_results(results, len(targets), final=True), reply_markup=result_kb)
            return

        if first_token in {"dup", "dedup", "查重", "去重"}:
            try:
                accounts = await client.list_accounts()
            except MuseAPIError as exc:
                await message.answer(f"❌ 读取账号池失败：{exc.user_message()}")
                return
            groups = find_duplicate_groups(accounts)
            if not groups:
                await message.answer("✅ 没有发现重复的 Cookie 账号（按 hatch_sess 会话令牌比对）。")
                return
            remove_ids = [str(item.get("id")) for g in groups for item in g.remove if item.get("id")]
            await message.answer(_dedup_text(groups), reply_markup=_confirm_kb(_store_selection(remove_ids)))
            return

        if first_token in {"clear", "clean", "清理", "清理失效"}:
            try:
                accounts = await client.list_accounts()
            except MuseAPIError as exc:
                await message.answer(f"❌ 读取账号池失败：{exc.user_message()}")
                return
            invalid = [a for a in accounts if _is_invalid_account(a)]
            if not invalid:
                await message.answer(
                    "当前没有已确认失效的 Cookie 账号（未测试/网络超时不算失效）。\n"
                    "可先发送 /cookies test 实测，再清理确认失效的账号。"
                )
                return
            ids = [str(a.get("id")) for a in invalid if a.get("id")]
            await message.answer(_confirm_text(invalid), reply_markup=_confirm_kb(_store_selection(ids)))
            return

        if first_token in {"del", "delete", "rm", "删除"}:
            target_arg = sanitize_label(raw_args.split(None, 1)[1]) if len(raw_args.split(None, 1)) > 1 else ""
            try:
                accounts = await client.list_accounts()
            except MuseAPIError as exc:
                await message.answer(f"❌ 读取账号池失败：{exc.user_message()}")
                return
            if not target_arg:
                rows = [
                    [
                        InlineKeyboardButton(
                            text=f"🗑 {sanitize_label(a.get('label') or '?')[:20]} ({str(a.get('id') or '')[:6]})",
                            callback_data=f"ck:one:{a.get('id')}",
                        )
                    ]
                    for a in accounts[:15]
                    if a.get("id")
                ]
                kb = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
                await message.answer(
                    "请选择要删除的账号（点击后弹出二次确认），或直接发送 /cookies del 标签名：",
                    reply_markup=kb,
                )
                return
            matches = [
                a
                for a in accounts
                if str(a.get("label") or "").lower() == target_arg.lower()
                or str(a.get("id") or "").startswith(target_arg)
            ]
            if not matches:
                await message.answer(f"没有找到标签或 ID 匹配「{target_arg}」的账号。")
                return
            ids = [str(a.get("id")) for a in matches if a.get("id")]
            await message.answer(_confirm_text(matches), reply_markup=_confirm_kb(_store_selection(ids)))
            return

        if args in {"scan", "扫描", "重新扫描"}:
            await message.answer("⏳ 正在扫描 Cookie 文件夹…")
            try:
                summary = await importer.scan_folder()
            except Exception as exc:  # noqa: BLE001
                logger.exception("Manual cookie folder scan failed")
                await message.answer(f"❌ 扫描失败：{exc}")
                return
            await message.answer(_format_scan_summary(summary))
            if settings.cookie_test_on_import:
                queued = importer.queue_test(
                    summary.outcomes,
                    notify=_make_test_notifier(bot, message.chat.id),
                )
                if queued:
                    await message.answer(f"🧪 已排队后台实测 {queued} 个新导入/更新的 Cookie，完成后通知你。")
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
                ok_text = _account_status_text(account)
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
                "• /cookies test [标签] 实测 Cookie 是否有效（失效会自动停用，发新 Cookie 会自动启用）",
                "• /cookies clear 弹按钮二次确认后清理失效 Cookie；/cookies del 标签 删除指定账号",
                "• /cookies dup Cookie 查重，弹按钮确认后保留每组有效期最长的账号",
            ]
        )
        await message.answer(
            truncate("\n".join(lines), 4000),
            reply_markup=_status_kb(accounts) if accounts else None,
        )

    @router.callback_query(F.data.startswith("ck:"))
    async def cookie_delete_callback(callback: CallbackQuery) -> None:
        if (
            callback.message is None
            or callback.message.chat.type != "private"
            or not settings.is_cookie_admin(callback.from_user.id)
        ):
            await callback.answer("只有 Cookie 管理员可在私聊操作。", show_alert=True)
            return

        body = (callback.data or "")[3:]
        action, _, token = body.partition(":")

        async def _safe_edit(text: str, kb: InlineKeyboardMarkup | None = None) -> None:
            try:
                await callback.message.edit_text(text, reply_markup=kb or _empty_kb())
            except TelegramAPIError as exc:
                logger.debug("Could not edit cookie confirmation message: %s", exc)

        if action == "x":
            _get_selection(token, pop=True)
            await _safe_edit("已取消删除，未改动任何 Cookie 账号。")
            await callback.answer("已取消")
            return

        async def _show_confirm(ids: list[str] | None = None, from_token: str = "") -> None:
            if from_token:
                stored = _get_selection(from_token)
                if stored is None:
                    await _safe_edit("该操作已过期，请重新发送 /cookies clear 或 /cookies del。")
                    return
                ids = stored
            if not ids:
                await _safe_edit("没有需要删除的目标账号。")
                return
            try:
                accounts = await client.list_accounts()
            except MuseAPIError as exc:
                await _safe_edit(f"❌ 读取账号池失败：{exc.user_message()}")
                return
            wanted = set(ids)
            targets = [a for a in accounts if str(a.get("id") or "") in wanted]
            if not targets:
                await _safe_edit("目标账号已不在账号池中，无需删除。")
                return
            ordered_ids = [str(a.get("id")) for a in targets]
            await _safe_edit(_confirm_text(targets), _confirm_kb(_store_selection(ordered_ids)))

        if action == "dup":
            try:
                accounts = await client.list_accounts()
            except MuseAPIError as exc:
                await _safe_edit(f"❌ 读取账号池失败：{exc.user_message()}")
                await callback.answer("读取失败")
                return
            groups = find_duplicate_groups(accounts)
            if not groups:
                await _safe_edit("✅ 没有发现重复的 Cookie 账号（按 hatch_sess 会话令牌比对）。")
                await callback.answer("没有重复")
                return
            remove_ids = [str(item.get("id")) for g in groups for item in g.remove if item.get("id")]
            await _safe_edit(_dedup_text(groups), _confirm_kb(_store_selection(remove_ids)))
            await callback.answer()
            return

        if action == "one":
            await _show_confirm(ids=[token])
            await callback.answer()
            return

        if action == "p":
            if token == "curinvalid":
                try:
                    accounts = await client.list_accounts()
                except MuseAPIError:
                    await callback.answer("读取账号池失败，请稍后再试。", show_alert=True)
                    return
                ids = [str(a.get("id")) for a in accounts if _is_invalid_account(a) and a.get("id")]
                await _show_confirm(ids=ids)
            else:
                await _show_confirm(from_token=token)
            await callback.answer()
            return

        if action == "c":
            ids = _get_selection(token, pop=True)
            if ids is None:
                await callback.answer("该确认已过期或已执行，请重新发起删除。", show_alert=True)
                return
            try:
                accounts = await client.list_accounts()
            except MuseAPIError as exc:
                await _safe_edit(f"❌ 删除前读取账号池失败：{exc.user_message()}")
                await callback.answer("操作失败")
                return
            targets = [a for a in accounts if str(a.get("id") or "") in set(ids)]
            if not targets:
                await _safe_edit("这些账号已不在账号池中，未做任何其他修改。")
                await callback.answer("无需删除")
                return

            deleted_lines: list[str] = []
            failed_lines: list[str] = []
            for account in targets:
                aid = str(account.get("id") or "")
                label = sanitize_label(account.get("label") or aid)
                try:
                    await client.delete_account(aid)
                except MuseAPIError as exc:
                    if exc.status_code == 404:
                        await db.mark_cookie_import_deleted(aid)
                        deleted_lines.append(f"{label}（{aid}，账号本已不存在）")
                    else:
                        failed_lines.append(f"{label}（{aid}）：{exc.user_message()}")
                except Exception as exc:  # noqa: BLE001
                    failed_lines.append(f"{label}（{aid}）：{type(exc).__name__}")
                else:
                    await db.mark_cookie_import_deleted(aid)
                    deleted_lines.append(f"{label}（ID: {aid}）")

            lines: list[str] = []
            if deleted_lines:
                lines.append(f"✅ 已删除 {len(deleted_lines)} 个 Cookie 账号：")
                lines.extend(f"• {line}" for line in deleted_lines)
            if failed_lines:
                lines.append("")
                lines.append(f"⚠️ {len(failed_lines)} 个删除失败：")
                lines.extend(f"• {line}" for line in failed_lines)
            await _safe_edit(truncate("\n".join(lines), 3900))
            await callback.answer("处理完成")
            return

        await callback.answer()

    @router.message(CookieTextFilter())
    async def cookie_text_message(message: Message, bot: Bot) -> None:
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
        if settings.cookie_test_on_import:
            queued = importer.queue_test(outcomes, notify=_make_test_notifier(bot, message.chat.id))
            if queued:
                await message.answer(f"🧪 已排队后台实测 {queued} 个 Cookie 会话（每个约 10–40 秒），完成后通知你。")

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
        if settings.cookie_test_on_import:
            queued = importer.queue_test(outcomes, notify=_make_test_notifier(bot, message.chat.id))
            if queued:
                await message.answer(f"🧪 已排队后台实测 {queued} 个 Cookie 会话（每个约 10–40 秒），完成后通知你。")

    return router
