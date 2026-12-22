"""Persistent generation queue and delivery worker."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import time
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramEntityTooLarge,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import FSInputFile

from .concurrency import TaskLimiter
from .config import Settings
from .constants import (
    JOB_KIND_IMAGE,
    JOB_KIND_VIDEO,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_DELIVERING,
    JOB_STATUS_FAILED,
    JOB_STATUS_PROCESSING,
    JOB_STATUS_QUEUED,
    JOB_STATUS_SUBMITTING,
    TELEGRAM_MAX_CAPTION,
    TELEGRAM_PHOTO_LIMIT_BYTES,
)
from .db import Database
from .formatting import format_job, format_media_too_large, truncate
from .media import (
    MediaPreparationError,
    build_reference_payload,
    guess_extension_from_content_type,
    new_job_id,
    remove_refs_dir,
    resolve_ref_path,
)
from .muse_client import (
    MediaDownloadError,
    MediaTooLargeError,
    MuseAPIError,
    MuseClient,
)

logger = logging.getLogger(__name__)

# The bot delivers one image per job.  Muse's chat model sometimes responds to
# an avatar request with several candidates and a question instead of an image
# attachment; the image task then fails with "模型未生成媒体，仅返回文本".
# Keep the model on the ordinary image-generation path so it returns one
# attachment directly.
IMAGE_PROMPT_GUARD = (
    "\n\n[输出要求：这是普通图片生成/编辑任务，不是设置账号头像。"
    "只生成并直接返回一张图片附件；不要生成多个候选，不要询问用户选择，"
    "也不要提出替用户更换账号头像。]"
)

SleepFunction = Callable[[float], Awaitable[None]]


class JobLimitError(RuntimeError):
    pass


class DeliveryError(RuntimeError):
    pass


class JobManager:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        client: MuseClient,
        bot: Bot,
        *,
        sleep: SleepFunction = asyncio.sleep,
        limiter: TaskLimiter | None = None,
    ) -> None:
        self.settings = settings
        self.limiter = limiter or TaskLimiter(settings.max_concurrent_tasks)
        self.db = db
        self.client = client
        self.bot = bot
        self._sleep = sleep
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._resume_queue: deque[str] = deque()
        self._wakeup = asyncio.Event()
        self._dispatcher: asyncio.Task[None] | None = None
        self._closing = False
        self._enqueue_lock = asyncio.Lock()
        self._last_status_edit: dict[str, tuple[str, float]] = {}
        self._tmp_root = self.settings.data_dir / "tmp"
        self._refs_root = self.settings.data_dir / "refs"

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> None:
        self._closing = False
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        self._refs_root.mkdir(parents=True, exist_ok=True)
        self._tmp_root.mkdir(parents=True, exist_ok=True)
        # Temp files are always safe to rebuild from the remote task.
        shutil.rmtree(self._tmp_root, ignore_errors=True)
        self._tmp_root.mkdir(parents=True, exist_ok=True)
        await self._prune_old_jobs()
        await self._cleanup_orphan_refs()
        await self._prepare_resumable_jobs()
        self._dispatcher = asyncio.create_task(self._dispatch_loop(), name="muse-job-dispatcher")

    async def stop(self) -> None:
        self._closing = True
        self._wakeup.set()
        if self._dispatcher is not None:
            self._dispatcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._dispatcher
            self._dispatcher = None
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    async def _prune_old_jobs(self) -> None:
        cutoff = time.time() - self.settings.job_retention_days * 86400
        try:
            old_jobs = await self.db.list_finished_jobs_before(cutoff)
            for job in old_jobs:
                await asyncio.to_thread(remove_refs_dir, self.settings.data_dir, job["id"])
            removed = await self.db.cleanup_finished_jobs(cutoff)
            if removed:
                logger.info("Pruned %s old job records", removed)
        except Exception:  # noqa: BLE001 - cleanup must not block startup
            logger.exception("Failed to prune old jobs")

    async def _cleanup_orphan_refs(self) -> None:
        try:
            active_ids = {job["id"] for job in await self.db.list_active_jobs()}
            if not self._refs_root.exists():
                return
            for entry in self._refs_root.iterdir():
                if entry.is_dir() and entry.name not in active_ids:
                    shutil.rmtree(entry, ignore_errors=True)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to clean orphan reference directories")

    async def _prepare_resumable_jobs(self) -> None:
        jobs = await self.db.list_resumable_jobs()
        for job in jobs:
            job_id = job["id"]
            status = job["status"]
            if status == JOB_STATUS_SUBMITTING:
                if job["kind"] == JOB_KIND_IMAGE and job.get("idempotency_key"):
                    if self._refs_available(job):
                        await self.db.update_job(job_id, status=JOB_STATUS_QUEUED)
                        logger.info("Requeued interrupted idempotent image job %s", job_id)
                    else:
                        await self._fail_job(job_id, "服务重启后参考素材已丢失，请重新提交任务。")
                elif job["kind"] == JOB_KIND_IMAGE:
                    await self._fail_job(
                        job_id,
                        "服务重启时图片任务缺少幂等键，无法安全重试，请重新提交。",
                    )
                else:
                    await self._fail_job(
                        job_id,
                        "服务重启时视频正在提交。为避免重复消耗额度，本次没有自动重试，请重新提交。",
                    )
            elif status in {JOB_STATUS_PROCESSING, JOB_STATUS_DELIVERING}:
                self._resume_queue.append(job_id)
            # queued jobs are picked up by the dispatcher from SQLite.

    def _refs_available(self, job: dict[str, Any]) -> bool:
        return all(resolve_ref_path(ref, self.settings.data_dir).is_file() for ref in (job.get("refs") or []))

    # ------------------------------------------------------------------
    # Public queue API
    # ------------------------------------------------------------------
    async def check_capacity(self, user_id: int) -> None:
        if await self.db.count_active_for_user(user_id) >= self.settings.max_active_jobs_per_user:
            raise JobLimitError(
                f"你最多同时进行 {self.settings.max_active_jobs_per_user} 个媒体任务，请等待现有任务完成或稍后再试。"
            )
        if await self.db.count_active_total() >= self.settings.max_total_active_jobs:
            raise JobLimitError("当前媒体队列已满，请稍后再试。")

    async def enqueue(
        self,
        *,
        user_id: int,
        chat_id: int,
        kind: str,
        prompt: str,
        params: dict[str, Any],
        refs: list[dict[str, Any]] | None = None,
        status_message_id: int | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        if kind not in {JOB_KIND_IMAGE, JOB_KIND_VIDEO}:
            raise ValueError("无效任务类型")
        prompt = prompt.strip()
        if not prompt:
            raise ValueError("任务提示词不能为空")
        async with self._enqueue_lock:
            await self.check_capacity(user_id)
            job_id = job_id or self._new_job_id(kind)
            now = time.time()
            job = await self.db.create_job(
                {
                    "id": job_id,
                    "user_id": user_id,
                    "chat_id": chat_id,
                    "kind": kind,
                    "status": JOB_STATUS_QUEUED,
                    "prompt": prompt,
                    "params": params,
                    "refs": refs or [],
                    "idempotency_key": f"muse-tg-{job_id}" if kind == JOB_KIND_IMAGE else None,
                    "status_message_id": status_message_id,
                    "created_at": now,
                    "updated_at": now,
                }
            )
        self._wakeup.set()
        return job

    @staticmethod
    def _new_job_id(kind: str) -> str:
        return new_job_id(kind)

    # ------------------------------------------------------------------
    # Dispatcher
    # ------------------------------------------------------------------
    async def _dispatch_loop(self) -> None:
        while not self._closing:
            self._wakeup.clear()
            try:
                await self._fill_slots()
            except Exception:  # noqa: BLE001
                logger.exception("Job dispatcher failed to fill slots")
            if self._wakeup.is_set():
                continue
            try:
                await asyncio.wait_for(self._wakeup.wait(), timeout=5.0)
            except TimeoutError:
                continue
            except asyncio.CancelledError:
                raise

    async def _fill_slots(self) -> None:
        while len(self._tasks) < min(self.settings.max_inflight_jobs, self.limiter.limit) and not self._closing:
            job: dict[str, Any] | None = None
            if self._resume_queue:
                job_id = self._resume_queue.popleft()
                if job_id in self._tasks:
                    continue
                candidate = await self.db.get_job(job_id)
                if candidate and candidate["status"] in {
                    JOB_STATUS_PROCESSING,
                    JOB_STATUS_DELIVERING,
                }:
                    job = candidate
                else:
                    continue
            else:
                # Workers waiting for a shared slot must remain queued in SQLite:
                # a restart must not mistake an unsent video for a submitted one.
                queued = await self.db.list_queued_jobs(limit=len(self._tasks) + 1)
                job = next((item for item in queued if item["id"] not in self._tasks), None)
                if not job:
                    break
            self._start_job(job)

    def _start_job(self, job: dict[str, Any]) -> None:
        job_id = job["id"]
        if job_id in self._tasks:
            return
        self._last_status_edit.pop(job_id, None)
        queued = job["status"] == JOB_STATUS_QUEUED
        task = asyncio.create_task(self._run_job_wrapper(job_id, queued=queued), name=f"muse-job-{job_id}")
        self._tasks[job_id] = task

    async def _run_job_wrapper(self, job_id: str, *, queued: bool) -> None:
        try:
            async with self.limiter.slot():
                if queued and not await self.db.claim_queued_job(job_id):
                    return
                await self._run_job(job_id)
        except asyncio.CancelledError:
            raise
        except MuseAPIError as exc:
            job = await self.db.get_job(job_id)
            if (
                job is not None
                and exc.retryable
                and job["kind"] == JOB_KIND_IMAGE
                and job["status"] == JOB_STATUS_SUBMITTING
                and int(job.get("attempts") or 0) < 3
            ):
                # Image submission is idempotent, so a transient overload/queue
                # error can be retried safely.  Video is excluded on purpose.
                logger.warning("Retrying image job %s after transient error: %s", job_id, exc)
                await self.db.update_job(
                    job_id,
                    status=JOB_STATUS_QUEUED,
                    error=exc.user_message(),
                )
                await self._sleep(3.0)
                requeued = await self.db.get_job(job_id)
                if requeued:
                    await self._refresh_status(requeued, force=True)
                return
            await self._fail_job(job_id, exc.user_message())
        except (MediaPreparationError, MediaDownloadError, DeliveryError) as exc:
            await self._fail_job(job_id, str(exc))
        except TelegramAPIError as exc:
            await self._fail_job(job_id, f"Telegram 发送失败：{exc}")
        except Exception:  # noqa: BLE001
            logger.exception("Unexpected job failure for %s", job_id)
            await self._fail_job(job_id, "Bot 内部错误，任务未能完成；请查看容器日志。")
        finally:
            self._tasks.pop(job_id, None)
            self._last_status_edit.pop(job_id, None)
            self._wakeup.set()

    async def _run_job(self, job_id: str) -> None:
        while True:
            job = await self.db.get_job(job_id)
            if not job:
                return
            status = job["status"]
            if status == JOB_STATUS_SUBMITTING:
                await self._submit(job)
            elif status == JOB_STATUS_PROCESSING:
                await self._poll(job)
            elif status == JOB_STATUS_DELIVERING:
                await self._deliver(job)
                return
            else:
                return

    # ------------------------------------------------------------------
    # Submit / poll
    # ------------------------------------------------------------------
    async def _submit(self, job: dict[str, Any]) -> None:
        job_id = job["id"]
        await self._refresh_status(job, force=True)
        refs = job.get("refs") or []
        ref_payload = await build_reference_payload(refs, data_dir=self.settings.data_dir)
        params = job.get("params") or {}
        prompt = job["prompt"]
        if job["kind"] == JOB_KIND_IMAGE:
            prompt = f"{prompt}{IMAGE_PROMPT_GUARD}"
        payload: dict[str, Any] = {
            "prompt": prompt,
            "model": params.get("model")
            or (self.settings.muse_image_model if job["kind"] == JOB_KIND_IMAGE else self.settings.muse_video_model),
        }
        if params.get("aspect_ratio"):
            payload["aspect_ratio"] = params["aspect_ratio"]
        if job["kind"] == JOB_KIND_IMAGE:
            payload["response_format"] = "url"
            payload.update(ref_payload)
            result = await self.client.create_image_task(
                payload,
                idempotency_key=str(job.get("idempotency_key") or f"muse-tg-{job_id}"),
            )
        else:
            if params.get("duration") is not None:
                payload["duration"] = int(params["duration"])
            if params.get("video_mode") in {"edit", "extend"}:
                payload["video_mode"] = params["video_mode"]
            payload.update(ref_payload)
            result = await self.client.create_video_task(payload)

        remote_id = str(result.get("id") or result.get("task_id") or "")
        if not remote_id:
            raise MuseAPIError("Muse2API 没有返回任务 ID")
        progress = int(result.get("progress") or 0)
        updated = await self.db.update_job(
            job_id,
            remote_id=remote_id,
            submitted_at=time.time(),
            status=JOB_STATUS_PROCESSING,
            progress=progress,
            refs=[],
            error=None,
        )
        # The refs are no longer needed once the remote task exists.  Keeping the
        # DB/disk order correct matters for crash recovery.
        await asyncio.to_thread(remove_refs_dir, self.settings.data_dir, job_id)
        logger.info("Job %s submitted as %s", job_id, remote_id)
        if updated:
            await self._refresh_status(updated, force=True)

    async def _poll(self, job: dict[str, Any]) -> None:
        job_id = job["id"]
        kind = job["kind"]
        interval = (
            self.settings.image_poll_interval_seconds
            if kind == JOB_KIND_IMAGE
            else self.settings.video_poll_interval_seconds
        )
        timeout = (
            self.settings.image_job_timeout_seconds
            if kind == JOB_KIND_IMAGE
            else self.settings.video_job_timeout_seconds
        )
        started = float(job.get("submitted_at") or job.get("created_at") or time.time())
        deadline = started + timeout
        last_progress = -1
        last_remote_status = ""

        while True:
            if time.time() >= deadline:
                raise MuseAPIError(
                    "等待生成超时。任务可能仍在 Muse2API 服务端执行，请先不要重复提交，可在管理面板确认任务状态。"
                )
            try:
                if kind == JOB_KIND_IMAGE:
                    data = await self.client.get_image_task(str(job["remote_id"]))
                else:
                    data = await self.client.get_video_task(str(job["remote_id"]))
            except MuseAPIError as exc:
                if exc.retryable and exc.status_code not in {401, 403, 404}:
                    logger.warning("Polling %s failed temporarily: %s", job_id, exc)
                    await self._sleep(min(interval * 2, 30))
                    continue
                raise

            remote_status = str(data.get("status") or "").lower()
            try:
                progress = int(data.get("progress") or 0)
            except (TypeError, ValueError):
                progress = 0
            if remote_status in {"completed", "succeeded", "success", "done"}:
                url = self._extract_result_url(kind, data)
                if not url:
                    raise MuseAPIError("Muse2API 显示任务完成，但没有返回媒体地址。")
                await self.db.update_job(
                    job_id,
                    status=JOB_STATUS_DELIVERING,
                    progress=100,
                    result_url=url,
                    error=None,
                )
                logger.info("Job %s finished generation", job_id)
                current = await self.db.get_job(job_id)
                if current:
                    await self._refresh_status(current, force=True)
                return
            if remote_status in {"failed", "error", "cancelled", "canceled"}:
                detail = data.get("error") or data.get("message") or data.get("detail")
                if isinstance(detail, (dict, list)):
                    detail = str(detail)
                message = str(detail).strip() if detail else "Muse2API 未返回具体原因。"
                raise MuseAPIError(f"生成失败：{message[:1200]}")

            if progress != last_progress or remote_status != last_remote_status:
                await self.db.update_job(job_id, progress=progress)
                current = await self.db.get_job(job_id)
                if current:
                    await self._refresh_status(current)
                last_progress = progress
                last_remote_status = remote_status

            await self._sleep(interval)

    @staticmethod
    def _extract_result_url(kind: str, data: dict[str, Any]) -> str:
        candidates: list[Any] = []
        result = data.get("result")
        if isinstance(result, dict):
            candidates.append(result.get("url"))
        candidates.append(data.get("url"))
        if kind == JOB_KIND_IMAGE:
            items = data.get("data")
            if isinstance(items, list) and items and isinstance(items[0], dict):
                candidates.append(items[0].get("url"))
        else:
            video = data.get("video")
            if isinstance(video, dict):
                candidates.append(video.get("url"))
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
        return ""

    # ------------------------------------------------------------------
    # Delivery
    # ------------------------------------------------------------------
    async def _deliver(self, job: dict[str, Any]) -> None:
        job_id = job["id"]
        result_url = str(job.get("result_url") or "")
        if not result_url:
            raise MuseAPIError("任务已完成，但没有可下载的媒体地址。")
        await self._refresh_status(job, force=True)
        self._tmp_root.mkdir(parents=True, exist_ok=True)
        kind = job["kind"]
        downloaded_size = 0
        suffix = self._result_suffix(result_url, ".mp4" if kind == JOB_KIND_VIDEO else ".img")
        target = self._tmp_root / f"{job_id}{suffix}"
        try:
            try:
                if kind == JOB_KIND_IMAGE:
                    download = await self.client.download_media(
                        result_url,
                        target,
                        max_bytes=self.settings.max_upload_bytes,
                    )
                else:
                    remote_id = str(job.get("remote_id") or "")
                    if remote_id:
                        download = await self.client.download_video_content(
                            remote_id,
                            target,
                            max_bytes=self.settings.max_upload_bytes,
                        )
                    else:
                        download = await self.client.download_media(
                            result_url,
                            target,
                            max_bytes=self.settings.max_upload_bytes,
                        )
                downloaded_size = download.size
                if kind == JOB_KIND_IMAGE:
                    better_suffix = guess_extension_from_content_type(download.content_type, target.suffix)
                    if better_suffix and better_suffix != target.suffix:
                        replacement = target.with_suffix(better_suffix)
                        target.replace(replacement)
                        target = replacement
                caption = truncate(
                    str(job.get("prompt") or "").strip() or "Muse2API 生成",
                    TELEGRAM_MAX_CAPTION - 32,
                )
                chat_id = int(job["chat_id"])
                if kind == JOB_KIND_IMAGE:
                    await self._send_image(chat_id, job_id, target, caption, downloaded_size)
                else:
                    await self._send_video(chat_id, job_id, target, caption, downloaded_size)
            except MediaTooLargeError as exc:
                await self._complete_undelivered_large(
                    job,
                    limit_bytes=exc.limit_bytes,
                    actual_bytes=exc.actual_bytes or downloaded_size or None,
                )
                return

            await self.db.update_job(
                job_id,
                status=JOB_STATUS_COMPLETED,
                delivered=True,
                finished_at=time.time(),
                progress=100,
                error=None,
            )
            logger.info("Job %s delivered", job_id)
            await self._finish_status_message(job)
        finally:
            with contextlib.suppress(OSError):
                target.unlink()

    def _result_suffix(self, result_url: str, fallback: str) -> str:
        suffix = Path(urlsplit(result_url).path).suffix.lower()
        allowed = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov", ".webm"}
        return suffix if suffix in allowed else fallback

    async def _send_image(self, chat_id: int, job_id: str, path: Path, caption: str, size: int) -> None:
        file = FSInputFile(path, filename=f"{job_id}{path.suffix}")
        if size <= TELEGRAM_PHOTO_LIMIT_BYTES:
            try:
                await self._retry_telegram(
                    lambda: self.bot.send_photo(
                        chat_id=chat_id,
                        photo=file,
                        caption=caption,
                    )
                )
                return
            except TelegramEntityTooLarge as exc:
                raise MediaTooLargeError(self.settings.max_upload_bytes, size) from exc
            except TelegramBadRequest:
                pass
        if size > self.settings.max_upload_bytes:
            raise MediaTooLargeError(self.settings.max_upload_bytes, size)
        try:
            await self._retry_telegram(
                lambda: self.bot.send_document(
                    chat_id=chat_id,
                    document=file,
                    caption=caption,
                )
            )
        except TelegramEntityTooLarge as exc:
            raise MediaTooLargeError(self.settings.max_upload_bytes, size) from exc

    async def _send_video(self, chat_id: int, job_id: str, path: Path, caption: str, size: int) -> None:
        if size > self.settings.max_upload_bytes:
            raise MediaTooLargeError(self.settings.max_upload_bytes, size)
        file = FSInputFile(path, filename=f"{job_id}.mp4")
        try:
            await self._retry_telegram(
                lambda: self.bot.send_video(
                    chat_id=chat_id,
                    video=file,
                    caption=caption,
                    supports_streaming=True,
                )
            )
            return
        except TelegramEntityTooLarge as exc:
            raise MediaTooLargeError(self.settings.max_upload_bytes, size) from exc
        except TelegramBadRequest:
            pass
        try:
            await self._retry_telegram(
                lambda: self.bot.send_document(
                    chat_id=chat_id,
                    document=file,
                    caption=caption,
                )
            )
        except TelegramEntityTooLarge as exc:
            raise MediaTooLargeError(self.settings.max_upload_bytes, size) from exc

    async def _retry_telegram(self, action: Callable[[], Awaitable[Any]]) -> Any:
        last_error: Exception | None = None
        for attempt in range(4):
            try:
                return await action()
            except TelegramRetryAfter as exc:
                last_error = exc
                await self._sleep(float(getattr(exc, "retry_after", 2)))
            except (TelegramNetworkError, TelegramServerError) as exc:
                last_error = exc
                await self._sleep(min(20.0, 2.0 * (2**attempt)))
            except (TelegramBadRequest, TelegramEntityTooLarge, TelegramAPIError):
                raise
        if last_error is not None:
            raise DeliveryError("Telegram 文件上传连续失败。") from last_error
        raise DeliveryError("Telegram 文件上传失败。")

    async def _complete_undelivered_large(
        self,
        job: dict[str, Any],
        *,
        limit_bytes: int,
        actual_bytes: int | None,
    ) -> None:
        job_id = job["id"]
        await self.db.update_job(
            job_id,
            status=JOB_STATUS_COMPLETED,
            delivered=False,
            finished_at=time.time(),
            progress=100,
            error=None,
        )
        message = format_media_too_large(limit_bytes, actual_bytes)
        link = self.client.public_media_url(str(job.get("result_url") or ""), self.settings.muse_public_base)
        if link:
            message += f"\n下载地址：{link}"
        await self._edit_status_text(job, message, parse_mode=None, force=True)

    async def _finish_status_message(self, job: dict[str, Any]) -> None:
        message_id = job.get("status_message_id")
        chat_id = job.get("chat_id")
        if not message_id or not chat_id:
            return
        try:
            await self.bot.delete_message(chat_id=int(chat_id), message_id=int(message_id))
        except TelegramAPIError:
            # A message older than 48h cannot be deleted. Leave a final state.
            await self._edit_status_text(job, "✅ 已生成并发送。", parse_mode=None, force=True)

    # ------------------------------------------------------------------
    # Failure and status helpers
    # ------------------------------------------------------------------
    async def _fail_job(self, job_id: str, message: str) -> None:
        job = await self.db.get_job(job_id)
        if not job or job["status"] in {JOB_STATUS_COMPLETED, JOB_STATUS_FAILED}:
            return
        message = message.strip() or "任务失败"
        if len(message) > 1500:
            message = message[:1497] + "…"
        result_url = job.get("result_url")
        updated = await self.db.update_job(
            job_id,
            status=JOB_STATUS_FAILED,
            error=message,
            finished_at=time.time(),
            delivered=False,
        )
        await asyncio.to_thread(remove_refs_dir, self.settings.data_dir, job_id)
        if updated:
            await self._edit_status_text(
                updated,
                format_job(updated),
                parse_mode=ParseMode.HTML,
                force=True,
            )
        logger.warning("Job %s failed%s: %s", job_id, f" (result {result_url})" if result_url else "", message)

    async def _refresh_status(self, job: dict[str, Any], *, force: bool = False) -> None:
        await self._edit_status_text(
            job,
            format_job(job),
            parse_mode=ParseMode.HTML,
            force=force,
        )

    async def _edit_status_text(
        self,
        job: dict[str, Any],
        text: str,
        *,
        parse_mode: ParseMode | None = ParseMode.HTML,
        force: bool = False,
    ) -> None:
        job_id = str(job["id"])
        chat_id = job.get("chat_id")
        message_id = job.get("status_message_id")
        if not chat_id or not message_id:
            return
        now = time.time()
        previous = self._last_status_edit.get(job_id)
        if (
            not force
            and previous
            and previous[0] == text
            and now - previous[1] < self.settings.status_edit_interval_seconds
        ):
            return
        try:
            await self.bot.edit_message_text(
                chat_id=int(chat_id),
                message_id=int(message_id),
                text=truncate(text, 4000),
                parse_mode=parse_mode,
                disable_web_page_preview=True,
            )
            self._last_status_edit[job_id] = (text, now)
        except TelegramBadRequest as exc:
            lowered = str(exc).lower()
            if "message is not modified" in lowered:
                self._last_status_edit[job_id] = (text, now)
                return
            if "message to edit not found" in lowered or "message not found" in lowered:
                # Status messages can be deleted by the user.  The final failure
                # will be sent separately if necessary by _send_fallback_notice.
                if force:
                    await self._send_fallback_notice(job, text, parse_mode=parse_mode)
                return
            logger.warning("Could not edit status message for %s: %s", job_id, exc)
        except TelegramAPIError as exc:
            logger.warning("Could not edit status message for %s: %s", job_id, exc)

    async def _send_fallback_notice(
        self,
        job: dict[str, Any],
        text: str,
        *,
        parse_mode: ParseMode | None = ParseMode.HTML,
    ) -> None:
        chat_id = job.get("chat_id")
        if not chat_id:
            return
        try:
            await self.bot.send_message(
                chat_id=int(chat_id),
                text=truncate(text, 4000),
                parse_mode=parse_mode,
                disable_web_page_preview=True,
            )
        except TelegramAPIError:
            logger.debug("Could not send fallback notice for job %s", job.get("id"))

    # ------------------------------------------------------------------
    # Testing helpers
    # ------------------------------------------------------------------
    async def wait_until_idle(self, timeout: float = 10.0) -> None:
        """Wait for currently submitted tasks to drain (test/operations helper)."""

        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self._tasks and not await self.db.list_queued_jobs(limit=1):
                return
            await asyncio.sleep(0.05)
        raise TimeoutError("任务队列没有在限定时间内清空")
