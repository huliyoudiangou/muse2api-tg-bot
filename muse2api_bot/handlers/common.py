"""Command and callback handlers for menus, settings, jobs and diagnostics."""

from __future__ import annotations

import logging
from typing import Any

from aiogram import Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message

from ..concurrency import TaskLimiter
from ..config import Settings
from ..constants import (
    DEFAULT_SYSTEM_PROMPT,
    IMAGE_RATIOS,
    VIDEO_DURATIONS,
    VIDEO_MODES,
    VIDEO_RATIOS,
)
from ..db import Database
from ..formatting import (
    escape_html,
    format_help,
    format_jobs_list,
    format_settings,
    format_welcome,
    truncate,
)
from ..keyboards import (
    help_keyboard,
    jobs_keyboard,
    main_menu_keyboard,
    settings_keyboard,
)
from ..muse_client import MuseAPIError, MuseClient

logger = logging.getLogger(__name__)


def _menu_text() -> str:
    return format_welcome()


async def _edit_callback_message(
    callback: CallbackQuery,
    text: str,
    *,
    keyboard: Any | None = None,
) -> None:
    if callback.message is None:
        return
    try:
        await callback.message.edit_text(
            truncate(text, 4000),
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            logger.debug("Could not edit menu message: %s", exc)
    except TelegramAPIError as exc:
        logger.debug("Could not edit menu message: %s", exc)


def build_common_router(
    settings: Settings,
    db: Database,
    client: MuseClient,
    *,
    limiter: TaskLimiter | None = None,
) -> Router:
    router = Router(name="common")

    async def _send_menu(message: Message) -> None:
        await message.answer(
            _menu_text(),
            reply_markup=main_menu_keyboard(),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )

    @router.message(CommandStart())
    async def start_command(message: Message) -> None:
        await _send_menu(message)

    @router.message(Command("menu"))
    async def menu_command(message: Message) -> None:
        await _send_menu(message)

    @router.message(Command("help"))
    async def help_command(message: Message) -> None:
        await message.answer(
            format_help(
                allowed_user_ids_count=len(settings.allowed_user_ids),
                max_concurrent_tasks=settings.max_concurrent_tasks,
                max_history=settings.max_history_messages,
            ),
            reply_markup=help_keyboard(),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )

    @router.message(Command("settings"))
    async def settings_command(message: Message) -> None:
        thread_id = int(message.message_thread_id or 0)
        chat = await db.get_chat_settings(int(message.chat.id), thread_id=thread_id)
        await message.answer(
            format_settings(chat, max_history=settings.max_history_messages),
            reply_markup=settings_keyboard(chat),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )

    @router.message(Command("clear", "reset"))
    async def clear_command(message: Message) -> None:
        removed = await db.clear_history(int(message.chat.id), thread_id=int(message.message_thread_id or 0))
        scope = "当前话题/会话" if message.chat.type == "private" else "本群当前话题全部成员的对话"
        await message.answer(f"🧹 已清空{scope}上下文（移除 {removed} 条消息）。\n设置和进行中的媒体任务不受影响。")

    @router.message(Command("system"))
    async def system_command(message: Message, command: CommandObject) -> None:
        thread_id = int(message.message_thread_id or 0)
        chat = await db.get_chat_settings(int(message.chat.id), thread_id=thread_id)
        args = (command.args or "").strip()
        if not args:
            current = chat.system_prompt.strip() or "（未设置）"
            await message.answer(
                "🧠 当前系统提示词：\n"
                f"<pre>{escape_html(truncate(current, 2500))}</pre>\n\n"
                "用 <code>/system 新的设定</code> 修改，<code>/system reset</code> 恢复默认。",
                parse_mode=ParseMode.HTML,
            )
            return
        if args.lower() in {"reset", "默认", "reset_default"}:
            await db.update_chat_settings(int(message.chat.id), thread_id, system_prompt=DEFAULT_SYSTEM_PROMPT)
            await message.answer("✅ 系统提示词已恢复默认。")
            return
        if len(args) > 8000:
            await message.answer("系统提示词过长（最多 8000 个字符）。")
            return
        await db.update_chat_settings(int(message.chat.id), thread_id, system_prompt=args)
        await message.answer("✅ 系统提示词已更新。上下文消息不会被删除。")

    @router.message(Command("jobs"))
    async def jobs_command(message: Message) -> None:
        jobs = await db.list_recent_jobs(int(message.chat.id), limit=10)
        await message.answer(
            format_jobs_list(jobs),
            reply_markup=jobs_keyboard(),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )

    @router.message(Command("status"))
    async def status_command(message: Message) -> None:
        lines = ["🩺 <b>Muse2API 状态</b>"]
        health_ok = False
        try:
            health = await client.healthz()
            health_ok = str(health.get("status") or "").lower() == "ok"
            lines.append(f"接口健康：{'✅ 正常' if health_ok else '⚠️ 异常'}")
        except MuseAPIError as exc:
            lines.append(f"接口健康：❌ {escape_html(exc.user_message())}")
        try:
            ready = await client.readyz()
            account_count = int(ready.get("accounts") or 0)
            browser = "运行中" if ready.get("browser_running") else "未运行"
            ready_status = str(ready.get("status") or "unknown")
            status_text = "✅ 就绪" if ready_status == "ready" else f"⚠️ {ready_status}"
            lines.append(f"服务状态：{status_text}")
            lines.append(f"可用账号：{account_count}")
            lines.append(f"浏览器：{browser}")
            if account_count == 0:
                lines.append("提示：还没有启用账号，请联系部署者。账号管理员可私聊使用 /cookies 查看状态。")
        except MuseAPIError as exc:
            lines.append(f"账号检查：❌ {escape_html(exc.user_message())}")

        try:
            stats = await db.count_by_status()
            active = sum(
                count
                for status, count in stats.items()
                if status in {"queued", "submitting", "processing", "delivering"}
            )
            queued = stats.get("queued", 0)
            lines.append(f"Bot 媒体队列：{active} 个进行/等待中，其中本地排队 {queued} 个")
        except Exception:  # noqa: BLE001
            logger.exception("Could not read queue stats")

        if limiter is not None:
            lines.append(f"问答和媒体共用并发：{limiter.active}/{limiter.limit}，等待名额：{limiter.waiting}")
            lines.append(f"媒体并发上限：{min(settings.max_inflight_jobs, limiter.limit)} 个")
        await message.answer("\n".join(lines), parse_mode=ParseMode.HTML, disable_web_page_preview=True)

    @router.message(Command("id"))
    async def id_command(message: Message) -> None:
        user_id = message.from_user.id if message.from_user else "未知"
        chat_type = message.chat.type
        lines = [
            f"👤 Telegram 用户 ID：<code>{user_id}</code>",
            f"💬 当前会话 ID：<code>{message.chat.id}</code>",
        ]
        if chat_type in {"group", "supergroup"}:
            lines.append("将当前会话 ID 填入 <code>ALLOW_GROUP_IDS</code>，即可允许本群成员使用普通问答和生成。")
        else:
            lines.append(
                "私聊用户 ID 可写入 <code>ALLOWED_USER_IDS</code>；"
                "只有 <code>COOKIE_ADMIN_USER_IDS</code> 里的用户能导入 Cookie。"
            )
        await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)

    @router.callback_query()
    async def callback_router(callback: CallbackQuery) -> None:
        if callback.message is None:
            await callback.answer("该消息已不可用。", show_alert=True)
            return
        chat_id = int(callback.message.chat.id)
        thread_id = int(callback.message.message_thread_id or 0)
        data = callback.data or ""
        if data.startswith("ck:"):
            return

        if data == "menu:close":
            await callback.answer()
            try:
                await callback.message.delete()
            except TelegramAPIError:
                await _edit_callback_message(callback, "菜单已关闭。可发送 /menu 重新打开。")
            return

        if data == "menu:home":
            await callback.answer()
            await _edit_callback_message(callback, _menu_text(), keyboard=main_menu_keyboard())
            return

        if data == "menu:help":
            await callback.answer()
            await _edit_callback_message(
                callback,
                format_help(
                    allowed_user_ids_count=len(settings.allowed_user_ids),
                    max_concurrent_tasks=settings.max_concurrent_tasks,
                    max_history=settings.max_history_messages,
                ),
                keyboard=help_keyboard(),
            )
            return

        if data == "menu:settings":
            await callback.answer()
            chat = await db.get_chat_settings(chat_id, thread_id=thread_id)
            await _edit_callback_message(
                callback,
                format_settings(chat, max_history=settings.max_history_messages),
                keyboard=settings_keyboard(chat),
            )
            return

        if data == "menu:jobs" or data == "jobs:refresh":
            await callback.answer()
            jobs = await db.list_recent_jobs(chat_id, limit=10)
            await _edit_callback_message(callback, format_jobs_list(jobs), keyboard=jobs_keyboard())
            return

        if data == "menu:clear":
            removed = await db.clear_history(chat_id, thread_id=thread_id)
            await callback.answer(f"已清空 {removed} 条上下文消息。")
            return

        if data == "settings:noop":
            await callback.answer("使用下方按钮调整。")
            return

        if data.startswith("quick:"):
            await callback.answer()
            await _send_quick_guide(callback, data)
            return

        if data.startswith("set:"):
            parts = data.split(":", 2)
            if len(parts) != 3:
                await callback.answer("操作无效。", show_alert=True)
                return
            _, field, value = parts
            mapping = {
                "ir": ("image_ratio", IMAGE_RATIOS, "图片画幅"),
                "vr": ("video_ratio", VIDEO_RATIOS, "视频画幅"),
                "vd": ("video_duration", tuple(str(v) for v in VIDEO_DURATIONS), "视频时长"),
                "vm": ("video_mode", VIDEO_MODES, "参考视频模式"),
            }
            if field not in mapping:
                await callback.answer("操作已过期。", show_alert=True)
                return
            key, allowed, label = mapping[field]
            if value not in allowed:
                await callback.answer("不支持的选项。", show_alert=True)
                return
            update_value: Any = value
            if key == "video_duration":
                update_value = int(value)
            try:
                chat = await db.update_chat_settings(chat_id, thread_id=thread_id, **{key: update_value})
            except ValueError as exc:
                await callback.answer(str(exc), show_alert=True)
                return
            await callback.answer(f"{label}已更新。")
            await _edit_callback_message(
                callback,
                format_settings(chat, max_history=settings.max_history_messages),
                keyboard=settings_keyboard(chat),
            )
            return

        await callback.answer("操作已过期。", show_alert=True)

    return router


async def _send_quick_guide(callback: CallbackQuery, data: str) -> None:
    if callback.message is None:
        return
    guides = {
        "quick:img": (
            "🎨 <b>生成图片</b>\n\n"
            "直接发送：<code>/img 一只橘猫在窗台晒太阳，水彩插画，竖屏</code>\n"
            "也可以发“画一张……”，系统会自动识别。\n"
            "当前画幅可在设置里调整，描述中的“竖屏/横屏/16:9”等会覆盖默认值。"
        ),
        "quick:vid": (
            "🎬 <b>生成视频</b>\n\n"
            "发送：<code>/vid 镜头缓缓推进，海浪拍打礁石，10秒，9:16</code>\n"
            "支持 4–30 秒、六种画幅。参考视频可以设为编辑或续拍。\n"
            "视频生成通常需要数分钟，完成后会自动发送。"
        ),
        "quick:edit": (
            "🖼 <b>修图 / 图生视频</b>\n\n"
            "发送一张或多张图片（可发相册），并附上修改要求。\n"
            "例如：<code>改成赛博朋克风格，保留人物</code>\n"
            "例如：<code>让画面自然流动起来，10秒，竖屏</code>\n\n"
            "不带说明的图片默认走修图；想看图问答请用 /ask。"
        ),
        "quick:ask": (
            "💬 <b>看图问答</b>\n\n"
            "发送图片并写：<code>/ask 这张图里有什么？</code>\n"
            "多张图片可以合并成一个相册，问题写在相册说明里。\n"
            "也可以直接给图片配一个明显的问题，Bot 会自动走看图对话。"
        ),
    }
    text = guides.get(data)
    if not text:
        return
    await callback.message.answer(
        text,
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )
