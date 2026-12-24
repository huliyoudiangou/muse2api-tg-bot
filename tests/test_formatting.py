from __future__ import annotations

from types import SimpleNamespace

from muse2api_bot.chat_service import build_chat_messages
from muse2api_bot.formatting import (
    escape_html,
    format_help,
    format_job,
    format_jobs_list,
    format_welcome,
    human_size,
    relative_time,
    split_message,
    truncate,
)
from muse2api_bot.middleware import is_group_message_addressed


def test_split_message_respects_limit() -> None:
    text = ("这是一个很长很长的段落。\n" * 500).strip()
    pieces = split_message(text, limit=500)
    assert len(pieces) > 1
    assert all(len(piece) <= 500 for piece in pieces)
    assert "".join(pieces).replace("\n", "") == text.replace("\n", "")


def test_truncate_and_escape() -> None:
    assert truncate("abcdef", 4) == "abc…"
    assert truncate("abc", 4) == "abc"
    assert escape_html("<b>&") == "&lt;b&gt;&amp;"


def test_human_size() -> None:
    assert human_size(0) == "0 B"
    assert human_size(1024) == "1.0 KB"
    assert human_size(3 * 1024 * 1024) == "3.0 MB"


def test_relative_time() -> None:
    now = 1_000_000.0
    assert relative_time(None, now=now) == "未知时间"
    assert relative_time(now - 5, now=now) == "刚刚"
    assert relative_time(now - 120, now=now) == "2 分钟前"
    assert relative_time(now - 7200, now=now) == "2 小时前"


def test_welcome_and_help_are_html_safe() -> None:
    assert "Muse2API" in format_welcome()
    help_text = format_help(
        allowed_user_ids_count=2,
        max_history=40,
    )
    assert "40 条消息" in help_text
    assert "{settings" not in help_text


def test_job_formatting_escapes_prompt() -> None:
    job = {
        "id": "img_1",
        "kind": "image",
        "status": "failed",
        "prompt": "<script>alert(1)</script>",
        "error": "bad <tag>",
        "created_at": 0,
        "progress": 0,
        "delivered": False,
    }
    text = format_job(job)
    assert "&lt;script&gt;" in text
    assert "<script>" not in text
    jobs_text = format_jobs_list([job])
    assert "&lt;script&gt;" in jobs_text


def test_format_chat_for_telegram_unwraps_and_spaces_items() -> None:
    from urllib.parse import quote

    from muse2api_bot.formatting import format_chat_for_telegram

    target = "https://github.com/stablyai/orca"
    wrapped = f"https://muse.ai/i?u={quote(target, safe='')}&h=abc123"
    raw = f"前五名是：\n1. stablyai/orca ({wrapped}) — 本周 +19,541\n\n\n2. Ray-lea/Argus ({wrapped}) — 本周 +11,651"
    out = format_chat_for_telegram(raw)
    assert f"1. stablyai/orca ({target})" in out
    assert f"\n\n2. Ray-lea/Argus ({target})" in out
    assert "\n\n\n" not in out and "muse.ai" not in out


def test_split_message_does_not_cut_urls() -> None:
    url = "https://www.reddit.com/r/popular/comments/abcdefgh/some_long_post_title_here/"
    text = ("介绍文字" * 20 + "\n") + ("背景说明 " * 250) + url + "\n后续补充内容"
    pieces = split_message(text, limit=300)
    assert len(pieces) >= 2
    joined = "".join(pieces)
    assert url in joined, "URL was split across Telegram messages"
    assert all(len(p) <= 420 for p in pieces)


def test_chat_messages() -> None:
    messages = build_chat_messages(
        system_prompt="be nice",
        history=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}],
        user_text="next",
        image_data_uris=["data:image/jpeg;base64,abc"],
    )
    assert messages[0] == {"role": "system", "content": "be nice"}
    assert messages[-1]["role"] == "user"
    content = messages[-1]["content"]
    assert content[0] == {"type": "text", "text": "next"}
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg")
    assert "hi" in str(messages)


def _message(text: str = "", caption: str = "", reply_to_bot: bool = False) -> SimpleNamespace:
    reply = SimpleNamespace(from_user=SimpleNamespace(id=99)) if reply_to_bot else None
    return SimpleNamespace(text=text, caption=caption, reply_to_message=reply)


def test_group_addressing() -> None:
    assert is_group_message_addressed(_message(text="/start"), bot_username="my_bot", bot_id=99)
    assert is_group_message_addressed(_message(caption="look @My_Bot"), bot_username="my_bot", bot_id=99)
    assert is_group_message_addressed(_message(reply_to_bot=True), bot_username="my_bot", bot_id=99)
    assert not is_group_message_addressed(_message(text="hello"), bot_username="my_bot", bot_id=99)
    assert not is_group_message_addressed(_message(text="hello @My_Bot_extra"), bot_username="my_bot", bot_id=99)
