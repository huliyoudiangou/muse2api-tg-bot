"""SQLite persistence for chat settings, history and generation jobs."""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import aiosqlite

from .constants import (
    DEFAULT_IMAGE_RATIO,
    DEFAULT_SYSTEM_PROMPT,
    DEFAULT_VIDEO_DURATION,
    DEFAULT_VIDEO_MODE,
    DEFAULT_VIDEO_RATIO,
    IMAGE_RATIOS,
    JOB_ACTIVE_STATUSES,
    JOB_KIND_IMAGE,
    JOB_KIND_VIDEO,
    JOB_STATUS_QUEUED,
    JOB_STATUSES,
    VIDEO_MAX_SECONDS,
    VIDEO_MIN_SECONDS,
    VIDEO_MODES,
    VIDEO_RATIOS,
)
from .models import ChatSettings

SCHEMA_VERSION = 4

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_settings (
    chat_id INTEGER NOT NULL,
    thread_id INTEGER NOT NULL DEFAULT 0,
    image_ratio TEXT NOT NULL,
    video_ratio TEXT NOT NULL,
    video_duration INTEGER NOT NULL,
    video_mode TEXT NOT NULL,
    system_prompt TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (chat_id, thread_id)
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    thread_id INTEGER NOT NULL DEFAULT 0,
    member_id INTEGER NOT NULL DEFAULT 0,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_chat_id ON messages(chat_id, id);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('image', 'video')),
    status TEXT NOT NULL,
    prompt TEXT NOT NULL,
    params TEXT NOT NULL DEFAULT '{}',
    refs TEXT NOT NULL DEFAULT '[]',
    remote_id TEXT,
    idempotency_key TEXT,
    progress INTEGER NOT NULL DEFAULT 0,
    status_message_id INTEGER,
    result_url TEXT,
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    delivered INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    submitted_at REAL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_user ON jobs(user_id, status);
CREATE INDEX IF NOT EXISTS idx_jobs_chat ON jobs(chat_id, created_at DESC);

CREATE TABLE IF NOT EXISTS cookie_imports (
    source TEXT NOT NULL,
    label TEXT NOT NULL,
    account_id TEXT NOT NULL,
    cookie_hash TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (source, label)
);
"""

_JOB_COLUMNS = (
    "id",
    "user_id",
    "chat_id",
    "kind",
    "status",
    "prompt",
    "params",
    "refs",
    "remote_id",
    "idempotency_key",
    "progress",
    "status_message_id",
    "result_url",
    "error",
    "attempts",
    "delivered",
    "created_at",
    "updated_at",
    "submitted_at",
    "finished_at",
)

_UPDATABLE_JOB_FIELDS = {
    "status",
    "params",
    "refs",
    "remote_id",
    "idempotency_key",
    "progress",
    "status_message_id",
    "result_url",
    "error",
    "attempts",
    "delivered",
    "submitted_at",
    "finished_at",
}

_SETTINGS_FIELDS = {"image_ratio", "video_ratio", "video_duration", "video_mode", "system_prompt"}

MAX_SYSTEM_PROMPT_CHARS = 8000


class DatabaseError(RuntimeError):
    pass


def _decode_json(value: Any, fallback: Any) -> Any:
    if value in (None, ""):
        return fallback
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._connection: aiosqlite.Connection | None = None

    @property
    def connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise DatabaseError("数据库尚未初始化")
        return self._connection

    async def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = await aiosqlite.connect(str(self.path), timeout=30)
        connection.row_factory = aiosqlite.Row
        self._connection = connection
        await connection.execute("PRAGMA journal_mode=WAL")
        await connection.execute("PRAGMA foreign_keys=ON")
        await connection.execute("PRAGMA busy_timeout=30000")
        # Upgrade legacy single-PK chat_settings (v3 and older) in place.
        async with connection.execute("PRAGMA table_info(chat_settings)") as cursor:
            settings_cols = {row["name"] for row in await cursor.fetchall()}
        if settings_cols and "thread_id" not in settings_cols:
            await connection.execute("ALTER TABLE chat_settings RENAME TO chat_settings_v3_backup")
            await connection.executescript(_SCHEMA)
            await connection.execute(
                "INSERT INTO chat_settings "
                "(chat_id, thread_id, image_ratio, video_ratio, video_duration, video_mode, system_prompt, updated_at) "
                "SELECT chat_id, 0, image_ratio, video_ratio, video_duration, video_mode, system_prompt, updated_at "
                "FROM chat_settings_v3_backup"
            )
            await connection.execute("DROP TABLE chat_settings_v3_backup")
        else:
            await connection.executescript(_SCHEMA)

        async with connection.execute("PRAGMA table_info(messages)") as cursor:
            columns = {row["name"] for row in await cursor.fetchall()}
        if "member_id" not in columns:
            await connection.execute("ALTER TABLE messages ADD COLUMN member_id INTEGER NOT NULL DEFAULT 0")
        if "thread_id" not in columns:
            await connection.execute("ALTER TABLE messages ADD COLUMN thread_id INTEGER NOT NULL DEFAULT 0")
        await connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_scope ON messages(chat_id, thread_id, member_id, id)"
        )
        await connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        await connection.commit()

    async def close(self) -> None:
        if self._connection is not None:
            await self._connection.close()
            self._connection = None

    # ------------------------------------------------------------------
    # Chat settings
    # ------------------------------------------------------------------
    async def get_chat_settings(self, chat_id: int, thread_id: int = 0) -> ChatSettings:
        cursor = await self.connection.execute(
            "SELECT * FROM chat_settings WHERE chat_id = ? AND thread_id = ?", (chat_id, thread_id)
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            await self.connection.execute(
                "INSERT OR IGNORE INTO chat_settings "
                "(chat_id, thread_id, image_ratio, video_ratio, video_duration, video_mode, system_prompt, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    chat_id,
                    thread_id,
                    DEFAULT_IMAGE_RATIO,
                    DEFAULT_VIDEO_RATIO,
                    DEFAULT_VIDEO_DURATION,
                    DEFAULT_VIDEO_MODE,
                    DEFAULT_SYSTEM_PROMPT,
                    time.time(),
                ),
            )
            await self.connection.commit()
            cursor = await self.connection.execute(
                "SELECT * FROM chat_settings WHERE chat_id = ? AND thread_id = ?", (chat_id, thread_id)
            )
            row = await cursor.fetchone()
            await cursor.close()
        if row is None:
            raise DatabaseError("无法读取会话设置")
        return ChatSettings(
            chat_id=int(row["chat_id"]),
            image_ratio=row["image_ratio"],
            video_ratio=row["video_ratio"],
            video_duration=int(row["video_duration"]),
            video_mode=row["video_mode"],
            system_prompt=row["system_prompt"],
            updated_at=float(row["updated_at"]),
        )

    async def update_chat_settings(self, chat_id: int, thread_id: int = 0, **fields: Any) -> ChatSettings:
        await self.get_chat_settings(chat_id, thread_id=thread_id)
        updates: dict[str, Any] = {}
        for key, value in fields.items():
            if key not in _SETTINGS_FIELDS:
                raise ValueError(f"不允许修改设置字段: {key}")
            if key == "image_ratio" and value not in IMAGE_RATIOS:
                raise ValueError("不支持的图片画幅")
            if key == "video_ratio" and value not in VIDEO_RATIOS:
                raise ValueError("不支持的视频画幅")
            if key == "video_duration":
                try:
                    value = int(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError("视频时长必须是整数") from exc
                if not VIDEO_MIN_SECONDS <= value <= VIDEO_MAX_SECONDS:
                    raise ValueError("视频时长必须在 4–30 秒之间")
            if key == "video_mode" and value not in VIDEO_MODES:
                raise ValueError("不支持的参考视频模式")
            if key == "system_prompt":
                value = str(value)
                if len(value) > MAX_SYSTEM_PROMPT_CHARS:
                    raise ValueError(f"系统提示词不能超过 {MAX_SYSTEM_PROMPT_CHARS} 个字符")
            updates[key] = value

        if updates:
            updates["updated_at"] = time.time()
            assignments = ", ".join(f"{key} = ?" for key in updates)
            values = [*list(updates.values()), chat_id, thread_id]
            await self.connection.execute(
                f"UPDATE chat_settings SET {assignments} WHERE chat_id = ? AND thread_id = ?", values
            )
            await self.connection.commit()
        return await self.get_chat_settings(chat_id, thread_id=thread_id)

    # ------------------------------------------------------------------
    # Conversation history
    # ------------------------------------------------------------------
    async def add_message(
        self,
        chat_id: int,
        role: str,
        content: str,
        *,
        max_messages: int,
        member_id: int = 0,
        thread_id: int = 0,
    ) -> None:
        if role not in {"user", "assistant"}:
            raise ValueError("无效的消息角色")
        await self.connection.execute(
            "INSERT INTO messages (chat_id, thread_id, member_id, role, content, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (chat_id, thread_id, member_id, role, content, time.time()),
        )
        if max_messages > 0:
            await self.connection.execute(
                "DELETE FROM messages WHERE chat_id = ? AND thread_id = ? AND member_id = ? AND id NOT IN ("
                "SELECT id FROM messages WHERE chat_id = ? AND thread_id = ? AND member_id = ? "
                "ORDER BY id DESC LIMIT ?"
                ")",
                (chat_id, thread_id, member_id, chat_id, thread_id, member_id, max_messages),
            )
        await self.connection.commit()

    async def get_history(
        self, chat_id: int, *, limit: int, member_id: int = 0, thread_id: int = 0
    ) -> list[dict[str, str]]:
        cursor = await self.connection.execute(
            "SELECT role, content FROM messages WHERE chat_id = ? AND thread_id = ? AND member_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (chat_id, thread_id, member_id, limit),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [{"role": str(row["role"]), "content": str(row["content"])} for row in reversed(rows)]

    async def clear_history(self, chat_id: int, thread_id: int = 0) -> int:
        cursor = await self.connection.execute(
            "DELETE FROM messages WHERE chat_id = ? AND thread_id = ?", (chat_id, thread_id)
        )
        await self.connection.commit()
        return max(0, cursor.rowcount or 0)

    # ------------------------------------------------------------------
    # Cookie imports
    # ------------------------------------------------------------------
    async def get_cookie_import(self, source: str, label: str) -> dict[str, Any] | None:
        cursor = await self.connection.execute(
            "SELECT source, label, account_id, cookie_hash, updated_at FROM cookie_imports "
            "WHERE source = ? AND label = ?",
            (source, label),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return dict(row) if row is not None else None

    async def upsert_cookie_import(
        self,
        *,
        source: str,
        label: str,
        account_id: str,
        cookie_hash: str,
    ) -> None:
        await self.connection.execute(
            "INSERT INTO cookie_imports (source, label, account_id, cookie_hash, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(source, label) DO UPDATE SET "
            "account_id = excluded.account_id, cookie_hash = excluded.cookie_hash, "
            "updated_at = excluded.updated_at",
            (source, label, account_id, cookie_hash, time.time()),
        )
        await self.connection.commit()

    async def mark_cookie_import_deleted(self, account_id: str) -> int:
        """Mark tracked imports for an account as deleted (tombstone).

        Empty account_id with preserved cookie_hash prevents unchanged drop-folder
        files from being auto-imported again on the next periodic scan.
        """
        cursor = await self.connection.execute(
            "UPDATE cookie_imports SET account_id = '', updated_at = ? WHERE account_id = ?",
            (time.time(), account_id),
        )
        await self.connection.commit()
        return max(0, cursor.rowcount or 0)

    async def list_cookie_imports(self) -> list[dict[str, Any]]:
        cursor = await self.connection.execute(
            "SELECT source, label, account_id, cookie_hash, updated_at FROM cookie_imports ORDER BY updated_at DESC"
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # Jobs
    # ------------------------------------------------------------------
    def _row_to_job(self, row: aiosqlite.Row) -> dict[str, Any]:
        job = dict(row)
        job["params"] = _decode_json(job.get("params"), {})
        job["refs"] = _decode_json(job.get("refs"), [])
        job["delivered"] = bool(job.get("delivered"))
        return job

    async def create_job(self, job: Mapping[str, Any]) -> dict[str, Any]:
        now = float(job.get("created_at") or time.time())
        kind = job.get("kind")
        if kind not in {JOB_KIND_IMAGE, JOB_KIND_VIDEO}:
            raise ValueError("无效任务类型")
        status = job.get("status", JOB_STATUS_QUEUED)
        if status not in JOB_STATUSES:
            raise ValueError("无效任务状态")

        values = {
            "id": job["id"],
            "user_id": int(job["user_id"]),
            "chat_id": int(job["chat_id"]),
            "kind": kind,
            "status": status,
            "prompt": str(job["prompt"]),
            "params": json.dumps(job.get("params") or {}, ensure_ascii=False),
            "refs": json.dumps(job.get("refs") or [], ensure_ascii=False),
            "remote_id": job.get("remote_id"),
            "idempotency_key": job.get("idempotency_key"),
            "progress": int(job.get("progress") or 0),
            "status_message_id": job.get("status_message_id"),
            "result_url": job.get("result_url"),
            "error": job.get("error"),
            "attempts": int(job.get("attempts") or 0),
            "delivered": 1 if job.get("delivered") else 0,
            "created_at": now,
            "updated_at": float(job.get("updated_at") or now),
            "submitted_at": job.get("submitted_at"),
            "finished_at": job.get("finished_at"),
        }
        placeholders = ", ".join("?" for _ in _JOB_COLUMNS)
        await self.connection.execute(
            f"INSERT INTO jobs ({', '.join(_JOB_COLUMNS)}) VALUES ({placeholders})",
            [values[column] for column in _JOB_COLUMNS],
        )
        await self.connection.commit()
        created = await self.get_job(str(job["id"]))
        if created is None:
            raise DatabaseError("任务写入后无法读取")
        return created

    async def get_job(self, job_id: str) -> dict[str, Any] | None:
        cursor = await self.connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,))
        row = await cursor.fetchone()
        await cursor.close()
        return self._row_to_job(row) if row is not None else None

    async def update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        if not fields:
            return await self.get_job(job_id)
        values: dict[str, Any] = {}
        for key, value in fields.items():
            if key not in _UPDATABLE_JOB_FIELDS:
                raise ValueError(f"不允许修改任务字段: {key}")
            if key == "status" and value not in JOB_STATUSES:
                raise ValueError("无效任务状态")
            if key in {"params", "refs"}:
                value = json.dumps(value, ensure_ascii=False)
            if key == "delivered":
                value = 1 if value else 0
            values[key] = value
        values["updated_at"] = time.time()
        assignments = ", ".join(f"{key} = ?" for key in values)
        await self.connection.execute(
            f"UPDATE jobs SET {assignments} WHERE id = ?",
            [*list(values.values()), job_id],
        )
        await self.connection.commit()
        return await self.get_job(job_id)

    async def claim_queued_job(self, job_id: str) -> bool:
        now = time.time()
        cursor = await self.connection.execute(
            "UPDATE jobs SET status = 'submitting', attempts = attempts + 1, updated_at = ? "
            "WHERE id = ? AND status = 'queued'",
            (now, job_id),
        )
        await self.connection.commit()
        return bool(cursor.rowcount)

    async def list_queued_jobs(self, limit: int = 10) -> list[dict[str, Any]]:
        cursor = await self.connection.execute(
            "SELECT * FROM jobs WHERE status = 'queued' ORDER BY created_at ASC, id ASC LIMIT ?",
            (limit,),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [self._row_to_job(row) for row in rows]

    async def list_resumable_jobs(self) -> list[dict[str, Any]]:
        cursor = await self.connection.execute(
            "SELECT * FROM jobs WHERE status IN ('submitting', 'processing', 'delivering') ORDER BY created_at ASC"
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [self._row_to_job(row) for row in rows]

    async def list_recent_jobs(self, chat_id: int, limit: int = 10) -> list[dict[str, Any]]:
        cursor = await self.connection.execute(
            "SELECT * FROM jobs WHERE chat_id = ? ORDER BY created_at DESC LIMIT ?",
            (chat_id, limit),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [self._row_to_job(row) for row in rows]

    async def list_active_jobs(self) -> list[dict[str, Any]]:
        placeholders = ", ".join("?" for _ in JOB_ACTIVE_STATUSES)
        cursor = await self.connection.execute(
            f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY created_at ASC",
            JOB_ACTIVE_STATUSES,
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [self._row_to_job(row) for row in rows]

    async def _count(self, where: str, params: Iterable[Any]) -> int:
        cursor = await self.connection.execute(f"SELECT COUNT(*) AS n FROM jobs WHERE {where}", tuple(params))
        row = await cursor.fetchone()
        await cursor.close()
        return int(row["n"]) if row is not None else 0

    async def count_active_for_user(self, user_id: int) -> int:
        placeholders = ", ".join("?" for _ in JOB_ACTIVE_STATUSES)
        return await self._count(
            f"user_id = ? AND status IN ({placeholders})",
            [user_id, *JOB_ACTIVE_STATUSES],
        )

    async def count_active_total(self) -> int:
        placeholders = ", ".join("?" for _ in JOB_ACTIVE_STATUSES)
        return await self._count(f"status IN ({placeholders})", JOB_ACTIVE_STATUSES)

    async def count_by_status(self) -> dict[str, int]:
        cursor = await self.connection.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")
        rows = await cursor.fetchall()
        await cursor.close()
        return {str(row["status"]): int(row["n"]) for row in rows}

    async def cleanup_finished_jobs(self, cutoff: float) -> int:
        cursor = await self.connection.execute(
            "DELETE FROM jobs WHERE status IN ('completed', 'failed') AND COALESCE(finished_at, updated_at) < ?",
            (cutoff,),
        )
        await self.connection.commit()
        return max(0, cursor.rowcount or 0)

    async def list_finished_jobs_before(self, cutoff: float) -> list[dict[str, Any]]:
        cursor = await self.connection.execute(
            "SELECT * FROM jobs WHERE status IN ('completed', 'failed') "
            "AND COALESCE(finished_at, updated_at) < ? ORDER BY created_at ASC",
            (cutoff,),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [self._row_to_job(row) for row in rows]
