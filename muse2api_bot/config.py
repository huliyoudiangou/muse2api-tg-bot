"""Environment-driven configuration.

The bot accepts the variable names used by this project and a few legacy names
from ``zam1238/muse2api-tg-bot`` so an existing deployment can migrate without
rewriting every secret.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .constants import (
    DEFAULT_CHAT_MODEL,
    DEFAULT_IMAGE_MODEL,
    DEFAULT_VIDEO_MODEL,
    MAX_REFERENCE_FILES,
)

TRUE_VALUES = {"1", "true", "yes", "on", "y"}
FALSE_VALUES = {"0", "false", "no", "off", "n", ""}


class ConfigError(ValueError):
    """Raised when an environment variable cannot be parsed safely."""


def _first(env: Mapping[str, str], *names: str, default: str = "") -> str:
    for name in names:
        value = env.get(name)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return default


def _bool(value: str, name: str, default: bool) -> bool:
    if value == "":
        return default
    lowered = value.strip().lower()
    if lowered in TRUE_VALUES:
        return True
    if lowered in FALSE_VALUES:
        return False
    raise ConfigError(f"{name} 必须是 true/false（当前值无法识别）")


def _int(value: str, name: str, default: int, *, minimum: int | None = None, maximum: int | None = None) -> int:
    if value == "":
        return default
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是整数") from exc
    if minimum is not None and parsed < minimum:
        raise ConfigError(f"{name} 不能小于 {minimum}")
    if maximum is not None and parsed > maximum:
        raise ConfigError(f"{name} 不能大于 {maximum}")
    return parsed


def _ids(value: str, name: str) -> frozenset[int]:
    if not value.strip():
        return frozenset()
    result: set[int] = set()
    for chunk in value.replace(";", ",").replace(" ", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            uid = int(chunk)
        except ValueError as exc:
            raise ConfigError(f"{name} 必须是用逗号分隔的 Telegram 数字用户 ID") from exc
        if uid <= 0:
            raise ConfigError(f"{name} 不能包含非正数")
        result.add(uid)
    if not result:
        raise ConfigError(f"{name} 未包含有效用户 ID")
    return frozenset(result)


def _chat_ids(value: str, name: str) -> frozenset[int]:
    """Parse group chat IDs. Supergroups legitimately use negative IDs."""

    if not value.strip():
        return frozenset()
    result: set[int] = set()
    for chunk in value.replace(";", ",").replace(" ", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            chat_id = int(chunk)
        except ValueError as exc:
            raise ConfigError(f"{name} 必须是用逗号分隔的 Telegram 群组数字 ID") from exc
        if chat_id >= 0:
            raise ConfigError(f"{name} 必须填写负数群组 ID，不能填写个人 ID")
        result.add(chat_id)
    if not result:
        raise ConfigError(f"{name} 未包含有效群组 ID")
    return frozenset(result)


def _required_http_url(value: str, name: str) -> str:
    parts = urlsplit(value.strip())
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ConfigError(f"{name} 必须是 http(s):// 开头的完整地址")
    if parts.username or parts.password:
        raise ConfigError(f"{name} 不要在地址中嵌入用户名或密码")
    if parts.query or parts.fragment:
        raise ConfigError(f"{name} 不能包含查询参数或片段")
    return value.strip().rstrip("/")


def normalize_api_base(value: str) -> str:
    """Return an OpenAI-style ``.../v1`` base, accepting a bare origin."""

    base = _required_http_url(value, "MUSE_API_BASE")
    parts = urlsplit(base)
    path = parts.path.rstrip("/")
    if not path:
        path = "/v1"
    elif not path.endswith("/v1"):
        path = f"{path}/v1"
    return urlunsplit((parts.scheme, parts.netloc, path, "", "")).rstrip("/")


def _normalize_public_base(value: str) -> str:
    if not value:
        return ""
    base = _required_http_url(value, "MUSE_PUBLIC_BASE")
    return base.rstrip("/")


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated runtime configuration.

    Secrets are excluded from ``repr`` so an accidental config dump cannot leak
    them into logs.
    """

    telegram_bot_token: str = field(repr=False)
    allowed_user_ids: frozenset[int] = frozenset()
    cookie_admin_user_ids: frozenset[int] = frozenset()
    allow_group_chats: bool = False
    group_allowed_chat_ids: frozenset[int] = frozenset()
    telegram_api_base: str = "https://api.telegram.org"
    telegram_local_mode: bool = False
    telegram_proxy: str | None = None
    telegram_request_timeout_seconds: int = 180
    telegram_drop_pending_updates: bool = False

    muse_api_base: str = "http://muse2api:10625/v1"
    muse_api_key: str = field(default="", repr=False)
    muse_api_key_file: Path | None = None
    muse_public_base: str = ""
    muse_chat_timeout_seconds: int = 600
    muse_chat_model: str = DEFAULT_CHAT_MODEL
    muse_image_model: str = DEFAULT_IMAGE_MODEL
    muse_video_model: str = DEFAULT_VIDEO_MODEL
    muse_startup_timeout_seconds: int = 90

    data_dir: Path = Path("data")
    cookie_dir: Path = Path("cookie-inbox")
    cookie_scan_interval_seconds: int = 60
    cookie_delete_message: bool = True
    cookie_max_file_kb: int = 256
    cookie_test_on_import: bool = True
    cookie_disable_invalid: bool = True
    cookie_test_timeout_seconds: int = 180
    log_level: str = "INFO"
    max_history_messages: int = 40
    auto_intent: bool = True
    max_active_jobs_per_user: int = 2
    max_inflight_jobs: int = 2
    max_total_active_jobs: int = 20
    max_concurrent_tasks: int = 2
    chat_queue_timeout_seconds: int = 45
    job_retention_days: int = 30
    image_job_timeout_seconds: int = 900
    video_job_timeout_seconds: int = 3600
    image_poll_interval_seconds: int = 3
    video_poll_interval_seconds: int = 5
    status_edit_interval_seconds: int = 8

    max_reference_files: int = MAX_REFERENCE_FILES
    reference_file_limit_mb: int = 20
    max_reference_total_mb: int = 60
    max_upload_mb: int = 50

    @property
    def max_reference_file_bytes(self) -> int:
        return self.reference_file_limit_mb * 1024 * 1024

    @property
    def max_reference_total_bytes(self) -> int:
        return self.max_reference_total_mb * 1024 * 1024

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def cookie_max_file_bytes(self) -> int:
        return self.cookie_max_file_kb * 1024

    @property
    def cookie_admin_ids(self) -> frozenset[int]:
        """Users allowed to import and inspect Muse cookies.

        Only an existing single-user deployment can omit the second variable.
        """

        if self.cookie_admin_user_ids:
            return self.cookie_admin_user_ids
        # Never silently turn a list of friends into account administrators.
        return self.allowed_user_ids if len(self.allowed_user_ids) == 1 else frozenset()

    @property
    def cookie_import_enabled(self) -> bool:
        return bool(self.cookie_admin_ids)

    def is_privileged(self, user_id: int | None) -> bool:
        """An open private chat is not an implicit grant of group admin rights."""
        return user_id in self.allowed_user_ids or user_id in self.cookie_admin_user_ids

    def is_cookie_admin(self, user_id: int | None) -> bool:
        if user_id is None:
            return False
        return user_id in self.cookie_admin_ids

    @property
    def api_root(self) -> str:
        return self.muse_api_base[:-3] if self.muse_api_base.endswith("/v1") else self.muse_api_base

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if environ is None else environ

        token = _first(env, "TELEGRAM_BOT_TOKEN", "TG_BOT_TOKEN", "TG_TOKEN")
        if not token:
            raise ConfigError("缺少 TELEGRAM_BOT_TOKEN（旧配置也支持 TG_TOKEN）")

        local_mode = _bool(_first(env, "TELEGRAM_LOCAL_MODE", default="false"), "TELEGRAM_LOCAL_MODE", False)
        telegram_api_base = _required_http_url(
            _first(env, "TELEGRAM_API_BASE", default="https://api.telegram.org"),
            "TELEGRAM_API_BASE",
        )
        if local_mode and telegram_api_base == "https://api.telegram.org":
            raise ConfigError("TELEGRAM_LOCAL_MODE=true 时必须同时设置本地 TELEGRAM_API_BASE")

        max_upload_default = 1900 if local_mode else 50
        reference_file_default = 40 if local_mode else 20

        allowed_raw = _first(env, "ALLOWED_USER_IDS", "ALLOWED_UID")
        allowed = _ids(allowed_raw, "ALLOWED_USER_IDS")
        cookie_admin_ids = _ids(
            _first(env, "COOKIE_ADMIN_USER_IDS", "COOKIE_ADMIN_IDS"),
            "COOKIE_ADMIN_USER_IDS",
        )
        group_chat_ids = _chat_ids(
            _first(env, "ALLOW_GROUP_IDS", "GROUP_CHAT_IDS", "ALLOWED_GROUP_IDS"),
            "ALLOW_GROUP_IDS",
        )

        api_key_file_raw = _first(env, "MUSE_API_KEY_FILE")
        api_key_file = Path(api_key_file_raw).expanduser() if api_key_file_raw else None

        data_dir_raw = _first(env, "BOT_DATA_DIR", default="data")
        cookie_dir_raw = _first(env, "COOKIE_DIR", default="cookie-inbox")
        cookie_scan_interval_seconds = _int(
            _first(env, "COOKIE_SCAN_INTERVAL_SECONDS", default="60"),
            "COOKIE_SCAN_INTERVAL_SECONDS",
            60,
            minimum=0,
            maximum=3600,
        )
        cookie_delete_message = _bool(
            _first(env, "COOKIE_DELETE_MESSAGE", default="true"),
            "COOKIE_DELETE_MESSAGE",
            True,
        )
        cookie_max_file_kb = _int(
            _first(env, "COOKIE_MAX_FILE_KB", default="256"),
            "COOKIE_MAX_FILE_KB",
            256,
            minimum=1,
            maximum=2048,
        )

        max_reference_files = _int(
            _first(env, "MAX_REFERENCE_FILES", default=str(MAX_REFERENCE_FILES)),
            "MAX_REFERENCE_FILES",
            MAX_REFERENCE_FILES,
            minimum=1,
            maximum=MAX_REFERENCE_FILES,
        )
        max_reference_total_mb = _int(
            _first(env, "MAX_REFERENCE_TOTAL_MB", default="60"),
            "MAX_REFERENCE_TOTAL_MB",
            minimum=1,
            default=60,
            maximum=100,
        )
        reference_file_limit_mb = _int(
            _first(env, "REFERENCE_FILE_LIMIT_MB", default=str(reference_file_default)),
            "REFERENCE_FILE_LIMIT_MB",
            default=reference_file_default,
            minimum=1,
            maximum=40,
        )
        if reference_file_limit_mb * 1024 * 1024 > max_reference_total_mb * 1024 * 1024:
            # A single file limit above the total limit is legal but useless and
            # almost always indicates a typo. Surface it instead of silently
            # allowing a confusing configuration.
            raise ConfigError("REFERENCE_FILE_LIMIT_MB 不能大于 MAX_REFERENCE_TOTAL_MB")

        proxy_raw = _first(env, "TELEGRAM_PROXY", "TG_PROXY")
        proxy = proxy_raw or None

        log_level = _first(env, "LOG_LEVEL", default="INFO").upper()
        if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ConfigError("LOG_LEVEL 必须是 DEBUG / INFO / WARNING / ERROR / CRITICAL")

        settings = cls(
            telegram_bot_token=token,
            allowed_user_ids=allowed,
            cookie_admin_user_ids=cookie_admin_ids,
            allow_group_chats=_bool(_first(env, "ALLOW_GROUP_CHATS", default="false"), "ALLOW_GROUP_CHATS", False),
            group_allowed_chat_ids=group_chat_ids,
            telegram_api_base=telegram_api_base,
            telegram_local_mode=local_mode,
            telegram_proxy=proxy,
            telegram_request_timeout_seconds=_int(
                _first(env, "TELEGRAM_REQUEST_TIMEOUT_SECONDS", default="180"),
                "TELEGRAM_REQUEST_TIMEOUT_SECONDS",
                180,
                minimum=10,
                maximum=3600,
            ),
            telegram_drop_pending_updates=_bool(
                _first(env, "TELEGRAM_DROP_PENDING_UPDATES", default="false"),
                "TELEGRAM_DROP_PENDING_UPDATES",
                False,
            ),
            muse_api_base=normalize_api_base(
                _first(env, "MUSE_API_BASE", "MUSE_BASE", default="http://muse2api:10625/v1")
            ),
            muse_api_key=_first(env, "MUSE_API_KEY", "MUSE_KEY"),
            muse_api_key_file=api_key_file,
            muse_public_base=_normalize_public_base(_first(env, "MUSE_PUBLIC_BASE", "MUSE2API_PUBLIC_BASE")),
            muse_chat_timeout_seconds=_int(
                _first(env, "MUSE_CHAT_TIMEOUT_SECONDS", "MUSE2API_CHAT_TIMEOUT", default="600"),
                "MUSE_CHAT_TIMEOUT_SECONDS",
                600,
                minimum=60,
                maximum=1800,
            ),
            muse_chat_model=_first(env, "MUSE_CHAT_MODEL", default=DEFAULT_CHAT_MODEL),
            muse_image_model=_first(env, "MUSE_IMAGE_MODEL", default=DEFAULT_IMAGE_MODEL),
            muse_video_model=_first(env, "MUSE_VIDEO_MODEL", default=DEFAULT_VIDEO_MODEL),
            muse_startup_timeout_seconds=_int(
                _first(env, "MUSE_STARTUP_TIMEOUT_SECONDS", default="90"),
                "MUSE_STARTUP_TIMEOUT_SECONDS",
                90,
                minimum=5,
                maximum=1800,
            ),
            data_dir=Path(data_dir_raw).expanduser(),
            cookie_dir=Path(cookie_dir_raw).expanduser(),
            cookie_scan_interval_seconds=cookie_scan_interval_seconds,
            cookie_delete_message=cookie_delete_message,
            cookie_max_file_kb=cookie_max_file_kb,
            cookie_test_on_import=_bool(
                _first(env, "COOKIE_TEST_ON_IMPORT", default="true"),
                "COOKIE_TEST_ON_IMPORT",
                True,
            ),
            cookie_disable_invalid=_bool(
                _first(env, "COOKIE_DISABLE_INVALID", default="true"),
                "COOKIE_DISABLE_INVALID",
                True,
            ),
            cookie_test_timeout_seconds=_int(
                _first(env, "COOKIE_TEST_TIMEOUT_SECONDS", default="180"),
                "COOKIE_TEST_TIMEOUT_SECONDS",
                180,
                minimum=60,
                maximum=600,
            ),
            log_level=log_level,
            max_history_messages=_int(
                _first(env, "MAX_HISTORY_MESSAGES", "MAX_HISTORY", default="40"),
                "MAX_HISTORY_MESSAGES",
                40,
                minimum=2,
                maximum=200,
            ),
            auto_intent=_bool(_first(env, "AUTO_INTENT", default="true"), "AUTO_INTENT", True),
            max_active_jobs_per_user=_int(
                _first(env, "MAX_ACTIVE_JOBS_PER_USER", default="2"),
                "MAX_ACTIVE_JOBS_PER_USER",
                2,
                minimum=1,
                maximum=20,
            ),
            max_inflight_jobs=_int(
                _first(env, "MAX_INFLIGHT_JOBS", default="2"),
                "MAX_INFLIGHT_JOBS",
                2,
                minimum=1,
                maximum=20,
            ),
            max_total_active_jobs=_int(
                _first(env, "MAX_TOTAL_ACTIVE_JOBS", default="20"),
                "MAX_TOTAL_ACTIVE_JOBS",
                20,
                minimum=1,
                maximum=200,
            ),
            max_concurrent_tasks=_int(
                _first(env, "MAX_CONCURRENT_TASKS", default="2"),
                "MAX_CONCURRENT_TASKS",
                2,
                minimum=1,
                maximum=20,
            ),
            chat_queue_timeout_seconds=_int(
                _first(env, "CHAT_QUEUE_TIMEOUT_SECONDS", default="45"),
                "CHAT_QUEUE_TIMEOUT_SECONDS",
                45,
                minimum=0,
                maximum=600,
            ),
            job_retention_days=_int(
                _first(env, "JOB_RETENTION_DAYS", default="30"),
                "JOB_RETENTION_DAYS",
                30,
                minimum=1,
                maximum=3650,
            ),
            image_job_timeout_seconds=_int(
                _first(env, "IMAGE_JOB_TIMEOUT_SECONDS", default="900"),
                "IMAGE_JOB_TIMEOUT_SECONDS",
                900,
                minimum=60,
                maximum=7200,
            ),
            video_job_timeout_seconds=_int(
                _first(env, "VIDEO_JOB_TIMEOUT_SECONDS", default="3600"),
                "VIDEO_JOB_TIMEOUT_SECONDS",
                3600,
                minimum=60,
                maximum=21600,
            ),
            image_poll_interval_seconds=_int(
                _first(env, "IMAGE_POLL_INTERVAL_SECONDS", default="3"),
                "IMAGE_POLL_INTERVAL_SECONDS",
                3,
                minimum=1,
                maximum=60,
            ),
            video_poll_interval_seconds=_int(
                _first(env, "VIDEO_POLL_INTERVAL_SECONDS", default="5"),
                "VIDEO_POLL_INTERVAL_SECONDS",
                5,
                minimum=1,
                maximum=120,
            ),
            status_edit_interval_seconds=_int(
                _first(env, "STATUS_EDIT_INTERVAL_SECONDS", default="8"),
                "STATUS_EDIT_INTERVAL_SECONDS",
                8,
                minimum=2,
                maximum=120,
            ),
            max_reference_files=max_reference_files,
            reference_file_limit_mb=reference_file_limit_mb,
            max_reference_total_mb=max_reference_total_mb,
            max_upload_mb=_int(
                _first(env, "MAX_UPLOAD_MB", default=str(max_upload_default)),
                "MAX_UPLOAD_MB",
                max_upload_default,
                minimum=1,
                maximum=1900,
            ),
        )

        if settings.max_active_jobs_per_user > settings.max_total_active_jobs:
            raise ConfigError("MAX_ACTIVE_JOBS_PER_USER 不能大于 MAX_TOTAL_ACTIVE_JOBS")
        if settings.max_inflight_jobs > settings.max_total_active_jobs:
            raise ConfigError("MAX_INFLIGHT_JOBS 不能大于 MAX_TOTAL_ACTIVE_JOBS")
        if settings.reference_file_limit_mb > 100:
            raise ConfigError("REFERENCE_FILE_LIMIT_MB 不能大于 100")
        if settings.cookie_admin_user_ids and settings.allowed_user_ids:
            missing = sorted(settings.cookie_admin_user_ids - settings.allowed_user_ids)
            if missing:
                listed = ", ".join(str(uid) for uid in missing)
                raise ConfigError(
                    f"COOKIE_ADMIN_USER_IDS 必须同时出现在 ALLOWED_USER_IDS 中，否则这些用户无法使用 Bot：{listed}"
                )
        if settings.group_allowed_chat_ids and not settings.allow_group_chats:
            raise ConfigError("设置 ALLOW_GROUP_IDS 前请先设置 ALLOW_GROUP_CHATS=true")
        return settings
