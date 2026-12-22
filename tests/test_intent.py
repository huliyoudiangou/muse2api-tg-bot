from __future__ import annotations

import pytest

from muse2api_bot.intent import (
    build_generation_params,
    default_prompt,
    detect_image_intent,
    detect_text_intent,
    detect_video_intent,
    looks_like_question,
    parse_hints,
    resolve_caption_action,
    split_command,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/img@mybot 一只猫", ("img", "一只猫")),
        ("/image 一只猫", ("img", "一只猫")),
        ("/video 海浪", ("vid", "海浪")),
        ("/ask 这是什么？", ("ask", "这是什么？")),
        ("普通文本", (None, "普通文本")),
        ("/unknown arg", ("unknown", "arg")),
        ("  /img   竖屏  ", ("img", "竖屏")),
    ],
)
def test_split_command(text: str, expected: tuple[str | None, str]) -> None:
    assert split_command(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "画一张橘猫晒太阳",
        "帮我画只猫",
        "画一张图",
        "生成一张海报",
        "做张壁纸",
        "设计一个 logo",
        "手机壁纸，雪山日出",
        "来张图",
        "帮我整张图，猫",
    ],
)
def test_image_intent(text: str) -> None:
    assert detect_text_intent(text) == "image"
    assert detect_image_intent(text)


@pytest.mark.parametrize(
    "text",
    [
        "做个视频，小猫奔跑",
        "生成一段10秒竖屏视频",
        "把这张图做成视频",
        "10秒竖屏视频，猫在跑",
        "让画面自然动起来，5秒",
    ],
)
def test_video_intent(text: str) -> None:
    assert detect_text_intent(text) == "video"
    assert detect_video_intent(text)


@pytest.mark.parametrize(
    "text",
    [
        "写一首关于霓虹夜雨的诗",
        "怎么生成图片",
        "如何制作视频",
        "生成视频脚本",
        "生成视频提示词",
        "画家是谁",
        "帮我把这段文字润色一下",
        "我来图书馆",
        "生成视频吗",
    ],
)
def test_chat_intent(text: str) -> None:
    assert detect_text_intent(text) == "chat"


def test_question_detection() -> None:
    assert looks_like_question("这张图是什么？")
    assert looks_like_question("图片里的文字是什么")
    assert looks_like_question("图中有哪些人")
    assert looks_like_question("描述一下这张图")
    assert looks_like_question("这张图里有什么吗")
    assert not looks_like_question("改成赛博朋克风格")


@pytest.mark.parametrize(
    ("caption", "kinds", "expected_action"),
    [
        ("", ["image"], "image"),
        ("", ["video"], "video"),
        ("这是什么？", ["image"], "chat"),
        ("图片里的文字是什么", ["image"], "chat"),
        ("图中有哪些人？", ["image"], "chat"),
        ("改成赛博朋克风格", ["image"], "image"),
        ("让画面自然动起来，5秒", ["image"], "video"),
        ("/ask 这张图里有什么？", ["image"], "chat"),
        ("/img 换成海报风格", ["image"], "image"),
        ("/vid 10秒", ["image"], "video"),
        ("", ["image", "image"], "image"),
        ("@Image1 换成海报", ["image"], "image"),
    ],
)
def test_caption_action(caption: str, kinds: list[str], expected_action: str) -> None:
    action, _ = resolve_caption_action(caption, kinds)
    assert action == expected_action


def test_caption_command_prompt_is_stripped() -> None:
    action, prompt = resolve_caption_action("/img 9:16 一只猫", ["image"])
    assert action == "image"
    assert prompt == "9:16 一只猫"


def test_hint_parsing(settings) -> None:
    result = parse_hints(
        "竖屏，10秒，续拍",
        "video",
        image_ratio="1:1",
        video_ratio="16:9",
        video_duration=6,
        video_mode="auto",
        ref_kinds=["video"],
    )
    assert result.ratio == "9:16"
    assert result.duration == 10
    assert result.video_mode == "extend"


def test_duration_is_clamped(settings) -> None:
    result = parse_hints(
        "99秒",
        "video",
        image_ratio="1:1",
        video_ratio="16:9",
        video_duration=6,
        video_mode="auto",
    )
    assert result.duration == 30


def test_settings_are_used_without_hints(settings) -> None:
    params = build_generation_params(
        "video",
        "镜头推进",
        settings,
        image_ratio="1:1",
        video_ratio="3:4",
        video_duration=10,
        video_mode="edit",
    )
    assert params["model"] == settings.muse_video_model
    assert params["aspect_ratio"] == "3:4"
    assert params["duration"] == 10
    assert "video_mode" not in params


def test_video_mode_requires_video_reference(settings) -> None:
    with_reference = build_generation_params(
        "video",
        "续拍",
        settings,
        image_ratio="1:1",
        video_ratio="16:9",
        video_duration=6,
        video_mode="auto",
        ref_kinds=["video"],
    )
    without_reference = build_generation_params(
        "video",
        "续拍",
        settings,
        image_ratio="1:1",
        video_ratio="16:9",
        video_duration=6,
        video_mode="auto",
        ref_kinds=["image"],
    )
    assert with_reference["video_mode"] == "extend"
    assert "video_mode" not in without_reference


def test_image_ratio_hint(settings) -> None:
    params = build_generation_params(
        "image",
        "横屏，海边日落",
        settings,
        image_ratio="1:1",
        video_ratio="16:9",
        video_duration=6,
        video_mode="auto",
    )
    assert params["aspect_ratio"] == "16:9"


def test_default_prompts() -> None:
    assert default_prompt("image")
    assert default_prompt("video")
