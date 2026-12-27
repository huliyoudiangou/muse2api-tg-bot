from __future__ import annotations

import pytest

from muse2api_bot.config import ConfigError, Settings, normalize_api_base


def minimal_env(**overrides: str) -> dict[str, str]:
    env = {
        "TELEGRAM_BOT_TOKEN": "123:token",
        "MUSE_API_BASE": "http://muse2api:10625/v1",
        "MUSE_API_KEY": "m2a_test",
    }
    env.update(overrides)
    return env


def test_required_bot_token() -> None:
    with pytest.raises(ConfigError, match="TELEGRAM_BOT_TOKEN"):
        Settings.from_env({"MUSE_API_BASE": "http://muse2api:10625"})


def test_default_muse_api_base_uses_10625() -> None:
    settings = Settings.from_env({"TELEGRAM_BOT_TOKEN": "1:t"})
    assert settings.muse_api_base == "http://muse2api:10625/v1"


def test_legacy_names_and_numeric_settings() -> None:
    settings = Settings.from_env(
        {
            "TG_TOKEN": "1:legacy-token",
            "ALLOWED_UID": "123",
            "MUSE_BASE": "http://localhost:10625",
            "MUSE_KEY": "legacy-key",
            "MAX_HISTORY": "12",
            "TG_PROXY": "socks5://127.0.0.1:1080",
            "AUTO_INTENT": "false",
            "TELEGRAM_DROP_PENDING_UPDATES": "yes",
        }
    )
    assert settings.telegram_bot_token == "1:legacy-token"
    assert settings.allowed_user_ids == frozenset({123})
    assert settings.muse_api_base == "http://localhost:10625/v1"
    assert settings.muse_api_key == "legacy-key"
    assert settings.max_history_messages == 12
    assert settings.auto_intent is False
    assert settings.telegram_proxy == "socks5://127.0.0.1:1080"
    assert settings.telegram_drop_pending_updates is True


def test_allowlist_accepts_commas_and_spaces() -> None:
    settings = Settings.from_env(minimal_env(ALLOWED_USER_IDS="123, 456 789"))
    assert settings.allowed_user_ids == frozenset({123, 456, 789})


@pytest.mark.parametrize("value", ["abc", "1,-2", "1,foo"])
def test_invalid_allowlist(value: str) -> None:
    with pytest.raises(ConfigError):
        Settings.from_env(minimal_env(ALLOWED_USER_IDS=value))


def test_api_base_normalization() -> None:
    assert normalize_api_base("https://example.com") == "https://example.com/v1"
    assert normalize_api_base("https://example.com/") == "https://example.com/v1"
    assert normalize_api_base("https://example.com/v1/") == "https://example.com/v1"
    assert normalize_api_base("https://example.com/muse") == "https://example.com/muse/v1"
    with pytest.raises(ConfigError):
        normalize_api_base("ftp://example.com")
    with pytest.raises(ConfigError):
        normalize_api_base("https://example.com/v1?key=bad")


def test_public_base_is_validated() -> None:
    settings = Settings.from_env(minimal_env(MUSE_PUBLIC_BASE="https://media.example.com/"))
    assert settings.muse_public_base == "https://media.example.com"
    with pytest.raises(ConfigError):
        Settings.from_env(minimal_env(MUSE_PUBLIC_BASE="not-a-url"))


def test_local_bot_api_defaults() -> None:
    settings = Settings.from_env(
        minimal_env(
            TELEGRAM_LOCAL_MODE="true",
            TELEGRAM_API_BASE="http://telegram-bot-api:8081",
        )
    )
    assert settings.telegram_local_mode is True
    assert settings.max_upload_mb == 1900
    assert settings.reference_file_limit_mb == 40


def test_local_mode_requires_explicit_api_base(tmp_path) -> None:
    with pytest.raises(ConfigError, match="TELEGRAM_API_BASE"):
        Settings.from_env(minimal_env(TELEGRAM_LOCAL_MODE="true", BOT_DATA_DIR=str(tmp_path)))


def test_reference_limits_are_safe() -> None:
    with pytest.raises(ConfigError):
        Settings.from_env(minimal_env(MAX_REFERENCE_FILES="11"))
    with pytest.raises(ConfigError):
        Settings.from_env(minimal_env(REFERENCE_FILE_LIMIT_MB="50", MAX_REFERENCE_TOTAL_MB="40"))


def test_cookie_import_settings(tmp_path) -> None:
    settings = Settings.from_env(
        minimal_env(
            BOT_DATA_DIR=str(tmp_path / "data"),
            COOKIE_DIR=str(tmp_path / "cookies"),
            COOKIE_SCAN_INTERVAL_SECONDS="0",
            COOKIE_DELETE_MESSAGE="false",
            COOKIE_MAX_FILE_KB="128",
        )
    )
    assert settings.cookie_dir == tmp_path / "cookies"
    assert settings.cookie_scan_interval_seconds == 0
    assert settings.cookie_delete_message is False
    assert settings.cookie_max_file_kb == 128
    assert settings.cookie_max_file_bytes == 128 * 1024

    with pytest.raises(ConfigError):
        Settings.from_env(minimal_env(COOKIE_SCAN_INTERVAL_SECONDS="-1"))
    with pytest.raises(ConfigError):
        Settings.from_env(minimal_env(COOKIE_MAX_FILE_KB="0"))


def test_cookie_validation_settings() -> None:
    default = Settings.from_env(minimal_env())
    assert default.cookie_test_on_import is True
    assert default.cookie_disable_invalid is True
    assert default.cookie_test_timeout_seconds == 180
    custom = Settings.from_env(
        minimal_env(
            COOKIE_TEST_ON_IMPORT="false",
            COOKIE_DISABLE_INVALID="false",
            COOKIE_TEST_TIMEOUT_SECONDS="90",
        )
    )
    assert custom.cookie_test_on_import is False
    assert custom.cookie_disable_invalid is False
    assert custom.cookie_test_timeout_seconds == 90
    with pytest.raises(ConfigError):
        Settings.from_env(minimal_env(COOKIE_TEST_TIMEOUT_SECONDS="10"))


def test_cookie_admins_and_group_settings() -> None:
    settings = Settings.from_env(minimal_env(ALLOWED_USER_IDS="1,2", COOKIE_ADMIN_USER_IDS="1"))
    assert settings.cookie_admin_ids == frozenset({1})
    assert settings.is_cookie_admin(1) is True
    assert settings.is_cookie_admin(2) is False
    assert settings.is_privileged(2) is True

    fallback = Settings.from_env(minimal_env(ALLOWED_USER_IDS="5"))
    assert fallback.cookie_admin_ids == frozenset({5})
    friends = Settings.from_env(minimal_env(ALLOWED_USER_IDS="5,6"))
    assert not friends.cookie_import_enabled
    assert not friends.is_cookie_admin(6)
    assert not friends.is_cookie_admin(None)

    nobody = Settings.from_env(minimal_env())
    assert nobody.cookie_admin_ids == frozenset()
    assert nobody.cookie_import_enabled is False

    groups = Settings.from_env(minimal_env(ALLOW_GROUP_CHATS="true", ALLOW_GROUP_IDS="-1001234, -1005678"))
    assert groups.group_allowed_chat_ids == frozenset({-1001234, -1005678})

    with pytest.raises(ConfigError, match="COOKIE_ADMIN_USER_IDS"):
        Settings.from_env(minimal_env(ALLOWED_USER_IDS="1", COOKIE_ADMIN_USER_IDS="9"))
    with pytest.raises(ConfigError, match="ALLOW_GROUP_CHATS"):
        Settings.from_env(minimal_env(ALLOW_GROUP_IDS="-1001234"))
    for bad in ("abc", "123", "0", ",,"):
        with pytest.raises(ConfigError, match="ALLOW_GROUP_IDS"):
            Settings.from_env(minimal_env(ALLOW_GROUP_CHATS="true", ALLOW_GROUP_IDS=bad))
    with pytest.raises(ConfigError, match="COOKIE_ADMIN_USER_IDS"):
        Settings.from_env(minimal_env(ALLOWED_USER_IDS="1", COOKIE_ADMIN_USER_IDS=",,"))


def test_concurrency_defaults() -> None:
    settings = Settings.from_env(minimal_env())
    assert settings.max_concurrent_tasks == 2
    assert settings.chat_queue_timeout_seconds == 45
    assert settings.max_inflight_jobs == 2
    assert settings.max_active_jobs_per_user == 2

    tuned = Settings.from_env(minimal_env(MAX_CONCURRENT_TASKS="1", CHAT_QUEUE_TIMEOUT_SECONDS="0"))
    assert tuned.max_concurrent_tasks == 1
    assert tuned.chat_queue_timeout_seconds == 0

    with pytest.raises(ConfigError):
        Settings.from_env(minimal_env(MAX_CONCURRENT_TASKS="0"))
    with pytest.raises(ConfigError):
        Settings.from_env(minimal_env(CHAT_QUEUE_TIMEOUT_SECONDS="-1"))


def test_chat_timeout_settings() -> None:
    assert Settings.from_env(minimal_env()).muse_chat_timeout_seconds == 600
    shared = Settings.from_env(minimal_env(MUSE2API_CHAT_TIMEOUT="900"))
    assert shared.muse_chat_timeout_seconds == 900
    override = Settings.from_env(minimal_env(MUSE2API_CHAT_TIMEOUT="900", MUSE_CHAT_TIMEOUT_SECONDS="450"))
    assert override.muse_chat_timeout_seconds == 450
    with pytest.raises(ConfigError):
        Settings.from_env(minimal_env(MUSE2API_CHAT_TIMEOUT="10"))


def test_log_level_validation() -> None:
    with pytest.raises(ConfigError):
        Settings.from_env(minimal_env(LOG_LEVEL="VERBOSE"))


def test_secrets_are_not_in_repr(tmp_path) -> None:
    settings = Settings.from_env(
        minimal_env(
            MUSE_API_KEY="super-secret-api-key",
            BOT_DATA_DIR=str(tmp_path),
        )
    )
    assert "super-secret-api-key" not in repr(settings)
    assert "123:token" not in repr(settings)
