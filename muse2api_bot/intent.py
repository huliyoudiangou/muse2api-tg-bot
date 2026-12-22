"""High-confidence text intent routing and prompt hint parsing.

The router avoids spending an extra LLM request on every message.  Explicit
commands always win; natural-language routing only catches fairly clear
requests and leaves everything else as normal chat.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .config import Settings
from .constants import (
    DEFAULT_IMAGE_RATIO,
    DEFAULT_VIDEO_RATIO,
    IMAGE_RATIOS,
    VIDEO_MAX_SECONDS,
    VIDEO_MIN_SECONDS,
    VIDEO_MODES,
    VIDEO_RATIOS,
)

COMMAND_ALIASES = {
    "image": "img",
    "images": "img",
    "picture": "img",
    "video": "vid",
    "videos": "vid",
    "chat": "ask",
}

_COMMAND_RE = re.compile(r"^/([A-Za-z][A-Za-z0-9_]*)(?:@\w+)?(?:\s+(.*))?$", re.S)
_RATIO_RE = re.compile(r"(?<!\d)(21:9|16:9|9:16|4:3|3:4|1:1)(?!\d)")
_DURATION_RE = re.compile(
    r"(?:(?:时长|duration)\s*[:：=]?\s*)?(?<!\d)(\d{1,2})\s*(?:秒钟|秒|sec(?:ond)?s?|s(?![A-Za-z]))",
    re.I,
)

_VIDEO_ACTION_RE = re.compile(
    r"(?:帮我|请|麻烦|给我|我想|我要|想|要)?\s*"
    r"(?:生成|制作|做成|做|拍|剪辑|合成|创作|来|出|整|搞)"
    r"[^。！？!?\n]{0,24}?(?:视频|短片|动画|动态影像|片子)",
    re.I,
)
_VIDEO_DIRECT_RE = re.compile(r"(?:图生视频|文生视频|生成视频|做个视频|拍个视频|生成一段视频)")
_VIDEO_MOTION_RE = re.compile(r"(?:让|把).{0,14}(?:动起来|动一动|自然流动|自然动)", re.I)
_IMAGE_ACTION_RE = re.compile(
    r"(?:帮我|请|麻烦|给我|我想|我要|想|要)?\s*"
    r"(?:画|绘制|设计|生成|制作|做|创作|来|出|整|搞)"
    r"[^。！？!?\n]{0,24}?(?:图片|图像|照片|插画|壁纸|海报|头像|封面|图标|logo|贴纸|表情包)",
    re.I,
)
_IMAGE_DRAW_RE = re.compile(
    r"(?:帮我|请|麻烦|给我|我想|我要|想|要)?\s*(?:画|绘制)(?:一|个|张|幅|只|副|组)",
    re.I,
)
_IMAGE_OBJECT_START_RE = re.compile(
    r"^(?:手机壁纸|电脑壁纸|壁纸|海报|插画|头像|logo|封面)\s*[，,：:\s]",
    re.I,
)
_IMAGE_SHORT_RE = re.compile(
    r"(?:来|做|整|搞|出)(?:一|个|张|幅|只|副|组)?(?:张|幅|个)?图(?=$|[，,。.！!？?\s])",
    re.I,
)
_HOWTO_WORDS = ("怎么", "如何", "怎样", "为什么", "是什么", "教程", "原理", "区别")
_QUESTION_START_RE = re.compile(
    r"^(?:这|那|它|图里|图中|这张|那这张|这个|那个)?\s*"
    r"(?:是什么|是谁|哪里|怎么样|什么意思|描述|解释|分析|识别|翻译|总结|提取)",
    re.I,
)
_VIDEO_SCRIPT_WORDS = ("脚本", "文案", "标题", "简介", "字幕", "分镜", "代码", "提示词", "教程")


@dataclass(frozen=True, slots=True)
class HintResult:
    ratio: str
    duration: int
    video_mode: str


def split_command(text: str) -> tuple[str | None, str]:
    """Split ``/img@bot prompt`` into ``("img", "prompt")``.

    Returns ``(None, text)`` for ordinary messages.
    """

    stripped = (text or "").strip()
    match = _COMMAND_RE.match(stripped)
    if not match:
        return None, stripped
    command = match.group(1).lower()
    command = COMMAND_ALIASES.get(command, command)
    return command, (match.group(2) or "").strip()


def _has_howto_prefix(text: str) -> bool:
    return any(word in text for word in _HOWTO_WORDS) and not any(
        marker in text for marker in ("帮我", "给我", "请你", "麻烦")
    )


def _looks_like_question_about_video(text: str) -> bool:
    return text.rstrip().endswith("吗") and not any(marker in text for marker in ("帮我", "给我", "请你", "麻烦"))


def detect_video_intent(text: str) -> bool:
    """Return True for a clear request to *make* a video."""

    clean = (text or "").strip()
    if not clean or any(word in clean for word in _VIDEO_SCRIPT_WORDS):
        return False
    if _has_howto_prefix(clean) or _looks_like_question_about_video(clean):
        return False
    if _VIDEO_DIRECT_RE.search(clean) or _VIDEO_ACTION_RE.search(clean) or _VIDEO_MOTION_RE.search(clean):
        return True
    # Shorthand such as "10秒竖屏视频，猫在跑" is common in the old bot.
    return bool(_DURATION_RE.search(clean) and "视频" in clean and not clean.endswith("?"))


def detect_image_intent(text: str) -> bool:
    """Return True for a clear request to *make* an image."""

    clean = (text or "").strip()
    if not clean:
        return False
    if _has_howto_prefix(clean) or _looks_like_question_about_video(clean):
        return False
    if any(word in clean for word in ("图片脚本", "绘画教程", "提示词教程")):
        return False
    return bool(
        _IMAGE_ACTION_RE.search(clean)
        or _IMAGE_DRAW_RE.search(clean)
        or _IMAGE_OBJECT_START_RE.search(clean)
        or _IMAGE_SHORT_RE.search(clean)
    )


def detect_text_intent(text: str) -> str:
    """Classify a plain message as ``video``, ``image`` or ``chat``."""

    if detect_video_intent(text):
        return "video"
    if detect_image_intent(text):
        return "image"
    return "chat"


def looks_like_question(text: str) -> bool:
    """Conservative detector used for image captions without an edit verb."""

    clean = (text or "").strip()
    if not clean:
        return False
    if "?" in clean or "？" in clean:
        return True
    for marker in ("是什么", "是谁", "为什么", "有什么", "有哪些", "哪里", "怎么", "如何"):
        if marker in clean:
            return True
    if clean.rstrip("。.!！ ").endswith("吗"):
        return True
    return bool(_QUESTION_START_RE.search(clean))


def resolve_caption_action(caption: str, ref_kinds: list[str]) -> tuple[str, str]:
    """Map a media caption to ``image``, ``video`` or ``chat``.

    ``ref_kinds`` contains one or more of ``image``, ``video``, ``audio`` and
    ``file``.  A bare image is still treated as an edit request (matching the
    old bot), while an obvious question is sent to vision chat.
    """

    command, args = split_command(caption)
    if command in {"img", "image"}:
        return "image", args
    if command in {"vid", "video"}:
        return "video", args
    if command == "ask":
        return "chat", args

    text = (caption or "").strip()
    has_non_image = any(kind != "image" for kind in ref_kinds)
    if has_non_image:
        return "video", text
    if not text:
        return "image", ""

    if detect_video_intent(text):
        return "video", text
    if detect_image_intent(text):
        return "image", text
    if looks_like_question(text):
        return "chat", text
    return "image", text


def default_prompt(kind: str) -> str:
    if kind == "video":
        return "让参考素材自然流畅地动起来，保持主体、场景与风格一致。"
    if kind == "image":
        return "优化并重绘这张图片，保持主体一致。"
    return "请描述并分析这张图片。"


def _ratio_hint(text: str, kind: str) -> str | None:
    supported = VIDEO_RATIOS if kind == "video" else IMAGE_RATIOS
    match = _RATIO_RE.search(text or "")
    if match:
        ratio = match.group(1)
        return ratio if ratio in supported else None

    lowered = (text or "").lower()
    word_ratios = (
        (("21:9", "超宽", "宽银幕", "ultrawide"), "21:9"),
        (("9:16", "竖屏", "竖向", "手机壁纸", "短视频", "portrait"), "9:16"),
        (("16:9", "横屏", "横向", "电脑壁纸", "宽屏", "landscape"), "16:9"),
        (("4:3",), "4:3"),
        (("3:4",), "3:4"),
        (("1:1", "正方形", "square"), "1:1"),
    )
    for words, ratio in word_ratios:
        if any(word in lowered for word in words):
            if ratio in supported:
                return ratio
            return None
    return None


def _duration_hint(text: str) -> int | None:
    match = _DURATION_RE.search(text or "")
    if not match:
        return None
    try:
        value = int(match.group(1))
    except ValueError:
        return None
    return max(VIDEO_MIN_SECONDS, min(VIDEO_MAX_SECONDS, value))


def _video_mode_hint(text: str, ref_kinds: list[str]) -> str | None:
    if "video" not in ref_kinds:
        return None
    clean = (text or "").strip()
    if any(word in clean for word in ("续拍", "延长", "继续拍", "接着拍", "接着往下拍", "continue")):
        return "extend"
    if any(word in clean for word in ("编辑", "修改视频", "改视频", "edit")):
        return "edit"
    return None


def parse_hints(
    text: str,
    kind: str,
    *,
    image_ratio: str,
    video_ratio: str,
    video_duration: int,
    video_mode: str,
    ref_kinds: list[str] | None = None,
) -> HintResult:
    """Merge explicit chat settings with lightweight hints in the prompt."""

    ref_kinds = ref_kinds or []
    ratio = image_ratio if kind == "image" else video_ratio
    duration = video_duration
    mode = video_mode

    hint_ratio = _ratio_hint(text, kind)
    if hint_ratio:
        ratio = hint_ratio

    if kind == "video":
        hint_duration = _duration_hint(text)
        if hint_duration is not None:
            duration = hint_duration
        hint_mode = _video_mode_hint(text, ref_kinds)
        if hint_mode:
            mode = hint_mode
        if mode not in VIDEO_MODES:
            mode = "auto"

    if kind == "image":
        ratio = ratio if ratio in IMAGE_RATIOS else DEFAULT_IMAGE_RATIO
        duration = video_duration
        mode = "auto"
    else:
        ratio = ratio if ratio in VIDEO_RATIOS else DEFAULT_VIDEO_RATIO

    return HintResult(ratio=ratio, duration=duration, video_mode=mode)


def build_generation_params(
    kind: str,
    text: str,
    settings: Settings,
    *,
    image_ratio: str,
    video_ratio: str,
    video_duration: int,
    video_mode: str,
    ref_kinds: list[str] | None = None,
) -> dict[str, object]:
    """Create the Muse2API request parameters stored with a job."""

    hints = parse_hints(
        text,
        kind,
        image_ratio=image_ratio,
        video_ratio=video_ratio,
        video_duration=video_duration,
        video_mode=video_mode,
        ref_kinds=ref_kinds,
    )
    if kind == "image":
        return {
            "model": settings.muse_image_model,
            "aspect_ratio": hints.ratio,
        }
    params: dict[str, object] = {
        "model": settings.muse_video_model,
        "aspect_ratio": hints.ratio,
        "duration": hints.duration,
    }
    if hints.video_mode in {"edit", "extend"} and "video" in (ref_kinds or []):
        params["video_mode"] = hints.video_mode
    return params
