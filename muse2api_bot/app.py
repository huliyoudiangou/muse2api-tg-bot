"""Application bootstrap, lifecycle and polling."""

from __future__ import annotations

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramNetworkError,
    TelegramUnauthorizedError,
)
from aiogram.types import BotCommand, ErrorEvent, Update

from . import __version__
from .chat_service import ChatService
from .concurrency import TaskLimiter
from .config import ConfigError, Settings
from .cookie_import import CookieImportService
from .db import Database
from .handlers.chat import build_chat_router
from .handlers.common import build_common_router
from .handlers.cookie import build_cookie_router
from .handlers.generation import build_generation_router
from .handlers.media import build_media_router
from .jobs import JobManager
from .middleware import AccessMiddleware
from .muse_client import MuseAPIError, MuseClient

logger = logging.getLogger(__name__)

BOT_COMMANDS = [
    BotCommand(command="start", description="打开菜单"),
    BotCommand(command="img", description="生成图片，例如 /img 橘猫，竖屏"),
    BotCommand(command="vid", description="生成视频，例如 /vid 海浪，10秒"),
    BotCommand(command="ask", description="看图问答或普通提问"),
    BotCommand(command="menu", description="打开快捷菜单"),
    BotCommand(command="settings", description="调整画幅、时长和视频模式"),
    BotCommand(command="jobs", description="查看最近任务"),
    BotCommand(command="clear", description="清空当前对话上下文"),
    BotCommand(command="system", description="查看或设置系统提示词"),
    BotCommand(command="status", description="检查 Muse2API 服务状态"),
    BotCommand(command="cookies", description="查看或扫描 Cookie 文件夹"),
    BotCommand(command="id", description="查看你的 Telegram 用户 ID"),
    BotCommand(command="help", description="查看完整使用说明"),
]


def configure_logging(settings: Settings | None = None) -> None:
    level = getattr(logging, settings.log_level) if settings is not None else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


async def _resolve_api_key(settings: Settings) -> str:
    if settings.muse_api_key:
        return settings.muse_api_key
    path = settings.muse_api_key_file
    if path is None:
        raise RuntimeError("没有 Muse2API Key：请设置 MUSE_API_KEY，或设置 MUSE_API_KEY_FILE 指向共享的密钥文件。")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settings.muse_startup_timeout_seconds

    async def read_once() -> str | None:
        try:
            text = await asyncio.to_thread(path.read_text, encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            logger.warning("无法读取 Muse2API Key 文件 %s：%s", path, exc)
            return None
        key = text.strip()
        return key or None

    while True:
        key = await read_once()
        if key:
            return key
        if loop.time() >= deadline:
            raise RuntimeError(
                f"等待 Muse2API Key 文件超时（{path}）。请确认 Muse2API 已启动，或直接设置 MUSE_API_KEY。"
            )
        await asyncio.sleep(1.0)


async def _wait_for_muse_api(client: MuseClient, settings: Settings) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settings.muse_startup_timeout_seconds
    last_message = ""
    while True:
        try:
            await client.healthz()
            await client.list_models()
            ready = await client.readyz()
            return ready
        except MuseAPIError as exc:
            last_message = exc.user_message()
            if exc.status_code in {401, 403}:
                raise RuntimeError("Muse2API 鉴权失败。请确认 MUSE_API_KEY 与 Muse2API 实例的 Key 一致。") from exc
            if loop.time() >= deadline:
                raise RuntimeError(f"无法连接 Muse2API（{settings.muse_api_base}）：{last_message}") from exc
            logger.warning("Muse2API 尚未就绪：%s（2 秒后重试）", last_message)
            await asyncio.sleep(2.0)


def _build_bot(settings: Settings) -> Bot:
    kwargs: dict = {
        "proxy": settings.telegram_proxy,
        "timeout": float(settings.telegram_request_timeout_seconds),
    }
    if settings.telegram_api_base != "https://api.telegram.org" or settings.telegram_local_mode:
        kwargs["api"] = TelegramAPIServer.from_base(settings.telegram_api_base, is_local=settings.telegram_local_mode)
    session = AiohttpSession(**kwargs)
    return Bot(
        token=settings.telegram_bot_token,
        session=session,
        default=DefaultBotProperties(
            parse_mode=None,
            link_preview_is_disabled=True,
        ),
    )


async def run() -> None:
    configure_logging()
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        logger.error("配置错误：%s", exc)
        raise SystemExit(2) from exc
    configure_logging(settings)
    logger.info("Starting Muse2API Telegram Bot %s", __version__)

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "refs").mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "tmp").mkdir(parents=True, exist_ok=True)
    try:
        settings.cookie_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.debug("Cookie folder is not creatable: %s", exc)

    db = Database(settings.data_dir / "bot.sqlite3")
    client: MuseClient | None = None
    bot: Bot | None = None
    manager: JobManager | None = None
    collector = None
    cookie_task: asyncio.Task[None] | None = None
    cookie_service: CookieImportService | None = None
    try:
        api_key = await _resolve_api_key(settings)
        client = MuseClient(settings.muse_api_base, api_key)
        await db.initialize()
        ready = await _wait_for_muse_api(client, settings)
        cookie_service = CookieImportService(settings, db, client)
        logger.info(
            "Cookie folder: %s (scan interval %ss)",
            settings.cookie_dir,
            settings.cookie_scan_interval_seconds,
        )
        try:
            cookie_summary = await cookie_service.scan_folder()
        except Exception:  # noqa: BLE001
            logger.exception("Startup cookie folder scan failed")
            cookie_summary = None
        if cookie_summary is not None:
            if cookie_summary.added or cookie_summary.updated or cookie_summary.errors:
                logger.info(
                    "Cookie folder startup scan: %s file(s), %s added, %s updated, %s skipped",
                    cookie_summary.files,
                    cookie_summary.added,
                    cookie_summary.updated,
                    cookie_summary.skipped,
                )
            for error in cookie_summary.errors[:5]:
                logger.warning("Cookie folder: %s", error)
            if cookie_summary.added or cookie_summary.updated:
                if settings.cookie_test_on_import:
                    queued = cookie_service.queue_test(cookie_summary.outcomes)
                    if queued:
                        logger.info(
                            "Cookie session live test queued in background for %s account(s)",
                            queued,
                        )
                try:
                    ready = await client.readyz()
                except MuseAPIError as exc:
                    logger.warning(
                        "Could not refresh Muse2API status after cookie import: %s",
                        exc.user_message(),
                    )
        accounts = int(ready.get("accounts") or 0)
        if accounts == 0:
            logger.warning(
                "Muse2API 当前没有启用账号。请把 Cookie 文件放入 %s，"
                "或私聊发送 Cookie 文件/字符串给 Bot，否则生成请求会失败。",
                settings.cookie_dir,
            )
        logger.info(
            "Muse2API ready: %s enabled account(s), browser=%s",
            accounts,
            bool(ready.get("browser_running")),
        )

        bot = _build_bot(settings)
        try:
            me = await bot.me()
        except TelegramUnauthorizedError as exc:
            raise RuntimeError("Telegram Bot Token 无效，请检查 TELEGRAM_BOT_TOKEN。") from exc
        except TelegramNetworkError as exc:
            raise RuntimeError("无法连接 Telegram Bot API，请检查网络、TELEGRAM_PROXY 或 TELEGRAM_API_BASE。") from exc
        await bot.delete_webhook(drop_pending_updates=settings.telegram_drop_pending_updates)
        try:
            await bot.set_my_commands(BOT_COMMANDS)
        except TelegramAPIError as exc:
            logger.warning("注册 Telegram 命令失败（不影响运行）：%s", exc)

        limiter = TaskLimiter(settings.max_concurrent_tasks)
        chat_service = ChatService(settings, db, client, bot, limiter=limiter)
        manager = JobManager(settings, db, client, bot, limiter=limiter)
        await manager.start()
        if settings.cookie_scan_interval_seconds > 0:
            cookie_task = asyncio.create_task(cookie_service.run_periodic())

        dp = Dispatcher()
        dp.message.outer_middleware(
            AccessMiddleware(
                settings,
                bot_username=me.username or "",
                bot_id=me.id,
            )
        )
        dp.callback_query.outer_middleware(
            AccessMiddleware(
                settings,
                bot_username=me.username or "",
                bot_id=me.id,
            )
        )
        # Cookie router is registered before common router so its specific `ck:`
        # callback buttons are not swallowed by the menu catch-all callback.
        dp.include_router(build_cookie_router(settings, db, client, cookie_service))
        dp.include_router(build_common_router(settings, db, client, limiter=limiter))
        dp.include_router(build_generation_router(settings, db, manager))
        media_router, collector = build_media_router(
            settings,
            db,
            chat_service,
            manager,
            bot=bot,
            bot_username=me.username or "",
            bot_id=me.id,
        )
        dp.include_router(media_router)
        dp.include_router(build_chat_router(settings, db, chat_service, manager))

        @dp.errors()
        async def handle_error(event: ErrorEvent) -> bool:  # noqa: ANN001
            logger.error(
                "Unhandled update error",
                exc_info=(
                    type(event.exception),
                    event.exception,
                    event.exception.__traceback__,
                ),
            )
            update: Update = event.update
            chat_id: int | None = None
            if update.message is not None:
                chat_id = update.message.chat.id
            elif update.callback_query is not None and update.callback_query.message is not None:
                chat_id = update.callback_query.message.chat.id
            if chat_id is not None and bot is not None:
                try:
                    await bot.send_message(
                        chat_id=chat_id,
                        text="⚠️ 处理请求时出现了内部错误，请稍后重试。",
                    )
                except TelegramAPIError:
                    pass
            return True

        logger.info(
            "Bot @%s is running (group_chats=%s, group_allowlist=%s, allowlist=%s, "
            "cookie_admins=%s, task_concurrency=%s, media_concurrency=%s, local_bot_api=%s)",
            me.username,
            settings.allow_group_chats,
            len(settings.group_allowed_chat_ids),
            len(settings.allowed_user_ids),
            len(settings.cookie_admin_ids),
            limiter.limit,
            min(limiter.limit, settings.max_inflight_jobs),
            settings.telegram_local_mode,
        )
        await dp.start_polling(
            bot,
            allowed_updates=dp.resolve_used_update_types(),
            handle_signals=True,
        )
    finally:
        if collector is not None:
            await collector.close()
        if manager is not None:
            await manager.stop()
        if cookie_task is not None:
            cookie_task.cancel()
            await asyncio.gather(cookie_task, return_exceptions=True)
        if cookie_service is not None:
            await cookie_service.close()
        if client is not None:
            await client.close()
        await db.close()
        if bot is not None:
            try:
                await bot.session.close()
            except Exception:  # noqa: BLE001
                pass


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        sys.exit(130)
