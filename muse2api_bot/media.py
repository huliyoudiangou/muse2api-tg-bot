"""Reference-media classification, download and payload encoding."""

from __future__ import annotations

import asyncio
import base64
import mimetypes
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import Message

from .config import Settings
from .constants import MAX_REFERENCE_FILES
from .formatting import human_size

# MIME -> (upstream reference bucket, canonical extension, canonical MIME)
MIME_TYPES: dict[str, tuple[str, str, str]] = {
    "image/jpeg": ("image", ".jpg", "image/jpeg"),
    "image/jpg": ("image", ".jpg", "image/jpeg"),
    "image/png": ("image", ".png", "image/png"),
    "image/gif": ("image", ".gif", "image/gif"),
    "image/webp": ("image", ".webp", "image/webp"),
    "image/heic": ("image", ".heic", "image/heic"),
    "image/heif": ("image", ".heif", "image/heif"),
    "image/avif": ("image", ".avif", "image/avif"),
    "video/mp4": ("video", ".mp4", "video/mp4"),
    "video/quicktime": ("video", ".mov", "video/quicktime"),
    "video/webm": ("video", ".webm", "video/webm"),
    "video/3gpp": ("video", ".3gp", "video/3gpp"),
    "audio/mpeg": ("audio", ".mp3", "audio/mpeg"),
    "audio/mp3": ("audio", ".mp3", "audio/mpeg"),
    "audio/wav": ("audio", ".wav", "audio/wav"),
    "audio/x-wav": ("audio", ".wav", "audio/wav"),
    "audio/wave": ("audio", ".wav", "audio/wav"),
    "audio/mp4": ("audio", ".m4a", "audio/mp4"),
    "audio/x-m4a": ("audio", ".m4a", "audio/mp4"),
    "audio/m4a": ("audio", ".m4a", "audio/mp4"),
    "audio/ogg": ("audio", ".ogg", "audio/ogg"),
    "audio/opus": ("audio", ".opus", "audio/opus"),
    "audio/flac": ("audio", ".flac", "audio/flac"),
    "audio/x-flac": ("audio", ".flac", "audio/flac"),
    "audio/aac": ("audio", ".aac", "audio/aac"),
    "application/pdf": ("file", ".pdf", "application/pdf"),
    "application/msword": ("file", ".doc", "application/msword"),
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (
        "file",
        ".docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
}

EXTENSIONS: dict[str, tuple[str, str, str]] = {
    ".jpg": ("image", ".jpg", "image/jpeg"),
    ".jpeg": ("image", ".jpg", "image/jpeg"),
    ".png": ("image", ".png", "image/png"),
    ".gif": ("image", ".gif", "image/gif"),
    ".webp": ("image", ".webp", "image/webp"),
    ".heic": ("image", ".heic", "image/heic"),
    ".heif": ("image", ".heif", "image/heif"),
    ".avif": ("image", ".avif", "image/avif"),
    ".mp4": ("video", ".mp4", "video/mp4"),
    ".mov": ("video", ".mov", "video/quicktime"),
    ".webm": ("video", ".webm", "video/webm"),
    ".3gp": ("video", ".3gp", "video/3gpp"),
    ".mp3": ("audio", ".mp3", "audio/mpeg"),
    ".wav": ("audio", ".wav", "audio/wav"),
    ".m4a": ("audio", ".m4a", "audio/mp4"),
    ".ogg": ("audio", ".ogg", "audio/ogg"),
    ".oga": ("audio", ".ogg", "audio/ogg"),
    ".opus": ("audio", ".opus", "audio/opus"),
    ".flac": ("audio", ".flac", "audio/flac"),
    ".aac": ("audio", ".aac", "audio/aac"),
    ".pdf": ("file", ".pdf", "application/pdf"),
    ".doc": ("file", ".doc", "application/msword"),
    ".docx": (
        "file",
        ".docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
}

BUCKET_NAMES = {
    "image": "images",
    "video": "videos",
    "audio": "audios",
    "file": "files",
}


class MediaPreparationError(RuntimeError):
    pass


class UnsupportedMediaError(MediaPreparationError):
    pass


def classify_media(mime: str | None, file_name: str | None) -> tuple[str, str, str]:
    """Return ``(kind, extension, canonical_mime)`` or raise."""

    normalized = (mime or "").split(";", 1)[0].strip().lower()
    if normalized in MIME_TYPES:
        return MIME_TYPES[normalized]
    suffix = Path(file_name or "").suffix.lower()
    if suffix in EXTENSIONS:
        return EXTENSIONS[suffix]
    if normalized == "application/octet-stream" and suffix in EXTENSIONS:
        return EXTENSIONS[suffix]
    if normalized.startswith("image/"):
        raise UnsupportedMediaError(
            f"暂不支持该图片格式（{normalized or suffix or '未知'}）。支持 jpg、png、gif、webp、heic、heif、avif。"
        )
    if normalized.startswith("video/"):
        raise UnsupportedMediaError(
            f"暂不支持该视频格式（{normalized or suffix or '未知'}）。支持 mp4、mov、webm、3gp。"
        )
    if normalized.startswith("audio/"):
        raise UnsupportedMediaError(
            f"暂不支持该音频格式（{normalized or suffix or '未知'}）。支持 mp3、wav、m4a、ogg、flac、aac、opus。"
        )
    raise UnsupportedMediaError("暂不支持这个文件类型。支持图片、视频、音频以及 pdf/doc/docx 文档。")


@dataclass(slots=True)
class IncomingMedia:
    file_id: str
    kind: str
    extension: str
    mime: str
    file_name: str
    file_size: int | None = None
    duration: int | None = None


def _file_info(obj: Any, default_name: str) -> tuple[str | None, int | None, str | None, int | None]:
    return (
        getattr(obj, "file_id", None),
        getattr(obj, "file_size", None),
        getattr(obj, "mime_type", None),
        getattr(obj, "duration", None),
    )


def incoming_media_from_message(message: Message) -> IncomingMedia | None:
    """Convert a Telegram photo/video/audio/document into a reference item."""

    if message.photo:
        photo = message.photo[-1]
        return IncomingMedia(
            file_id=photo.file_id,
            kind="image",
            extension=".jpg",
            mime="image/jpeg",
            file_name=f"photo_{message.message_id}.jpg",
            file_size=getattr(photo, "file_size", None),
        )

    candidates: list[tuple[str, Any, str]] = []
    for attr, default_name in (
        ("animation", f"animation_{message.message_id}.mp4"),
        ("video", f"video_{message.message_id}.mp4"),
        ("video_note", f"video_note_{message.message_id}.mp4"),
        ("audio", f"audio_{message.message_id}.mp3"),
        ("voice", f"voice_{message.message_id}.ogg"),
        ("document", f"document_{message.message_id}"),
    ):
        obj = getattr(message, attr, None)
        if obj is not None:
            candidates.append((attr, obj, default_name))
            break

    if not candidates:
        return None

    attr, obj, default_name = candidates[0]
    file_id, file_size, mime, duration = _file_info(obj, default_name)
    if not file_id:
        return None
    file_name = getattr(obj, "file_name", None) or default_name

    if attr == "voice":
        kind, extension, canonical_mime = "audio", ".ogg", "audio/ogg"
        file_name = f"voice_{message.message_id}.ogg"
    elif attr in {"video", "animation", "video_note"}:
        kind, extension, canonical_mime = "video", ".mp4", "video/mp4"
        if attr == "animation":
            file_name = getattr(obj, "file_name", None) or default_name
        elif attr == "video_note":
            file_name = f"video_note_{message.message_id}.mp4"
    elif attr == "audio":
        kind, extension, canonical_mime = classify_media(mime, file_name)
        if kind != "audio":
            kind, extension, canonical_mime = "audio", ".mp3", "audio/mpeg"
    elif attr == "document":
        kind, extension, canonical_mime = classify_media(mime, file_name)
    else:  # pragma: no cover - kept for future message media types
        return None

    if kind == "video" and duration is not None and duration > 120:
        raise UnsupportedMediaError("参考视频最长支持 120 秒。")
    return IncomingMedia(
        file_id=file_id,
        kind=kind,
        extension=extension,
        mime=canonical_mime,
        file_name=file_name,
        file_size=file_size,
        duration=duration,
    )


def new_job_id(kind: str) -> str:
    import secrets

    prefix = "vid" if kind == "video" else "img"
    return f"{prefix}_{secrets.token_hex(5)}"


def refs_dir(data_dir: Path, job_id: str) -> Path:
    return data_dir / "refs" / job_id


def remove_refs_dir(data_dir: Path, job_id: str) -> None:
    shutil.rmtree(refs_dir(data_dir, job_id), ignore_errors=True)


def temp_dir(data_dir: Path, name: str) -> Path:
    return data_dir / "tmp" / name


async def save_media_items(
    bot: Bot,
    items: list[IncomingMedia],
    *,
    data_dir: Path,
    destination: Path,
    settings: Settings,
) -> list[dict[str, Any]]:
    """Download validated reference files and return DB-friendly metadata."""

    if not items:
        raise MediaPreparationError("没有收到可用的参考素材。")
    if len(items) > settings.max_reference_files or len(items) > MAX_REFERENCE_FILES:
        raise MediaPreparationError(f"一次最多附带 {settings.max_reference_files} 个参考素材。")

    declared_total = sum(item.file_size or 0 for item in items)
    if declared_total > settings.max_reference_total_bytes:
        raise MediaPreparationError(f"参考素材总大小超过 {settings.max_reference_total_mb} MiB。")

    destination.mkdir(parents=True, exist_ok=True)
    saved: list[dict[str, Any]] = []
    total = 0
    try:
        for index, item in enumerate(items, start=1):
            if item.file_size is not None and item.file_size > settings.max_reference_file_bytes:
                raise MediaPreparationError(
                    f"{item.file_name} 大小 {human_size(item.file_size)}，超过单个参考素材 "
                    f"{settings.reference_file_limit_mb} MiB 的限制。"
                )
            try:
                file = await bot.get_file(item.file_id)
            except TelegramAPIError as exc:
                raise MediaPreparationError(
                    f"无法读取 Telegram 文件 {item.file_name}（可能超过 Bot API 下载限制）。"
                ) from exc
            if not file.file_path:
                raise MediaPreparationError(f"Telegram 没有返回 {item.file_name} 的文件路径。")
            remote_size = getattr(file, "file_size", None)
            if remote_size is not None and remote_size > settings.max_reference_file_bytes:
                raise MediaPreparationError(f"{item.file_name} 大小 {human_size(remote_size)}，超过单个参考素材上限。")

            path = destination / f"{index:03d}{item.extension}"
            try:
                await bot.download_file(file.file_path, destination=path, timeout=120)
            except TelegramAPIError as exc:
                raise MediaPreparationError(f"下载参考素材 {item.file_name} 失败。") from exc
            except (OSError, ValueError) as exc:
                raise MediaPreparationError(f"写入参考素材 {item.file_name} 失败。") from exc

            if not path.exists():
                raise MediaPreparationError(f"参考素材 {item.file_name} 下载后不存在。")
            actual_size = path.stat().st_size
            total += actual_size
            if actual_size > settings.max_reference_file_bytes:
                raise MediaPreparationError(
                    f"{item.file_name} 超过单个参考素材 {settings.reference_file_limit_mb} MiB 的限制。"
                )
            if total > settings.max_reference_total_bytes:
                raise MediaPreparationError(f"参考素材总大小超过 {settings.max_reference_total_mb} MiB 的限制。")

            try:
                relative = path.relative_to(data_dir)
            except ValueError:
                relative = path
            saved.append(
                {
                    "kind": item.kind,
                    "path": str(relative).replace("\\", "/"),
                    "mime": item.mime,
                    "file_name": item.file_name,
                    "size": actual_size,
                }
            )
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return saved


def resolve_ref_path(ref: dict[str, Any], data_dir: Path) -> Path:
    path = Path(str(ref["path"]))
    return path if path.is_absolute() else data_dir / path


def _data_uri(path: Path, mime: str) -> str:
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


async def build_reference_payload(refs: list[dict[str, Any]], *, data_dir: Path) -> dict[str, list[str]]:
    """Read local references into typed data-URL arrays for Muse2API JSON."""

    if not refs:
        return {}
    grouped: dict[str, list[str]] = {}
    for ref in refs:
        kind = str(ref.get("kind") or "")
        bucket = BUCKET_NAMES.get(kind)
        if not bucket:
            continue
        path = resolve_ref_path(ref, data_dir)
        if not path.is_file():
            raise MediaPreparationError("参考素材文件已丢失，请重新提交任务。")
        uri = await asyncio.to_thread(_data_uri, path, str(ref.get("mime") or "application/octet-stream"))
        grouped.setdefault(bucket, []).append(uri)
    return grouped


async def build_chat_image_payload(refs: list[dict[str, Any]], *, data_dir: Path) -> list[str]:
    if any(ref.get("kind") != "image" for ref in refs):
        raise UnsupportedMediaError("看图问答只支持图片，不支持视频、音频或文档。")
    payload: list[str] = []
    for ref in refs:
        path = resolve_ref_path(ref, data_dir)
        if not path.is_file():
            raise MediaPreparationError("图片文件已丢失，请重新发送。")
        payload.append(await asyncio.to_thread(_data_uri, path, str(ref.get("mime") or "image/jpeg")))
    return payload


def guess_extension_from_content_type(content_type: str, fallback: str) -> str:
    normalized = (content_type or "").split(";", 1)[0].strip().lower()
    if normalized in MIME_TYPES:
        return MIME_TYPES[normalized][1]
    guessed = mimetypes.guess_extension(normalized or "")
    return guessed or fallback
