"""Explicit /img and /vid commands plus a reusable text submission helper."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from ..config import Settings
from ..db import Database
from ..intent import build_generation_params
from ..jobs import JobManager
from ..media import new_job_id
from ..submission import ensure_capacity, submit_generation


async def submit_text_generation(
    message: Message,
    *,
    kind: str,
    prompt: str,
    settings: Settings,
    db: Database,
    manager: JobManager,
) -> dict | None:
    if not message.from_user:
        return None
    prompt = prompt.strip()
    if not prompt:
        await message.answer(
            "请描述你希望生成的内容。例如：\n"
            "/img 一只橘猫在窗台晒太阳，水彩插画，竖屏\n"
            "/vid 镜头缓缓推进，海浪拍打礁石，10秒，9:16"
        )
        return None
    if not await ensure_capacity(message, manager):
        return None
    chat = await db.get_chat_settings(int(message.chat.id), thread_id=int(message.message_thread_id or 0))
    params = build_generation_params(
        kind,
        prompt,
        settings,
        image_ratio=chat.image_ratio,
        video_ratio=chat.video_ratio,
        video_duration=chat.video_duration,
        video_mode=chat.video_mode,
    )
    job_id = new_job_id(kind)
    return await submit_generation(
        manager,
        settings,
        message=message,
        job_id=job_id,
        kind=kind,
        prompt=prompt,
        params=params,
        refs=[],
    )


def build_generation_router(
    settings: Settings,
    db: Database,
    manager: JobManager,
) -> Router:
    router = Router(name="generation")

    @router.message(Command("img", "image"))
    async def img_command(message: Message, command: CommandObject) -> None:
        await submit_text_generation(
            message,
            kind="image",
            prompt=command.args or "",
            settings=settings,
            db=db,
            manager=manager,
        )

    @router.message(Command("vid", "video"))
    async def vid_command(message: Message, command: CommandObject) -> None:
        await submit_text_generation(
            message,
            kind="video",
            prompt=command.args or "",
            settings=settings,
            db=db,
            manager=manager,
        )

    return router
