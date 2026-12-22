"""Helpers shared by text and media generation handlers."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.types import Message

from .config import Settings
from .formatting import escape_html, format_queue_ack, truncate
from .jobs import JobLimitError, JobManager
from .media import remove_refs_dir

logger = logging.getLogger(__name__)

PREPARING_TEXT = "📥 正在接收参考素材，请稍候…"


async def ensure_capacity(message: Message, manager: JobManager) -> bool:
    try:
        await manager.check_capacity(int(message.from_user.id))
    except JobLimitError as exc:
        await message.answer(str(exc))
        return False
    return True


async def send_preparing_status(message: Message) -> Message:
    return await message.answer(PREPARING_TEXT)


async def edit_status_error(message: Message, text: str) -> None:
    try:
        await message.edit_text(truncate(text, 4000), parse_mode=None)
    except TelegramAPIError:
        pass


async def submit_generation(
    manager: JobManager,
    settings: Settings,
    *,
    message: Message,
    kind: str,
    prompt: str,
    params: dict[str, Any],
    job_id: str,
    refs: list[dict[str, Any]] | None = None,
    status_message: Message | None = None,
) -> dict[str, Any] | None:
    """Create the job, sending an acknowledgement message when necessary."""

    user_id = int(message.from_user.id)
    chat_id = int(message.chat.id)
    refs = refs or []

    if status_message is None:
        try:
            status_message = await message.answer(
                format_queue_ack(job_id, kind),
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except TelegramAPIError:
            await _cleanup_refs(settings, job_id)
            raise

    try:
        return await manager.enqueue(
            job_id=job_id,
            user_id=user_id,
            chat_id=chat_id,
            kind=kind,
            prompt=prompt,
            params=params,
            refs=refs,
            status_message_id=status_message.message_id,
        )
    except (JobLimitError, ValueError) as exc:
        await _cleanup_refs(settings, job_id)
        error_text = f"❌ 无法创建任务：{exc}"
        await _edit_task_error(status_message, error_text)
        return None
    except Exception:  # noqa: BLE001
        logger.exception("Could not enqueue job %s", job_id)
        await _cleanup_refs(settings, job_id)
        await _edit_task_error(status_message, "❌ 创建任务时出现内部错误，请稍后重试。")
        return None


async def _edit_task_error(status_message: Message, error_text: str) -> None:
    try:
        await status_message.edit_text(escape_html(error_text), parse_mode=ParseMode.HTML)
    except TelegramAPIError:
        pass


async def _cleanup_refs(settings: Settings, job_id: str) -> None:
    await asyncio.to_thread(remove_refs_dir, settings.data_dir, job_id)
