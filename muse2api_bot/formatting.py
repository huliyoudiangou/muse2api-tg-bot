"""User-facing text formatting helpers."""

from __future__ import annotations

import html
import time

from .constants import (
    JOB_KIND_VIDEO,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_FAILED,
    JOB_STATUS_ICONS,
    JOB_STATUS_LABELS,
    JOB_STATUS_PROCESSING,
    TELEGRAM_MAX_MESSAGE,
    VIDEO_MODE_LABELS,
)
from .models import ChatSettings


def escape_html(value: object) -> str:
    return html.escape(str(value), quote=False)


def truncate(value: str, limit: int, suffix: str = "…") -> str:
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    if len(suffix) >= limit:
        return value[:limit]
    return value[: limit - len(suffix)].rstrip() + suffix


def human_size(num_bytes: int | None) -> str:
    if num_bytes is None:
        return "未知"
    value = float(max(0, num_bytes))
    units = ("B", "KB", "MB", "GB")
    index = 0
    while value >= 1024 and index < len(units) - 1:
        value /= 1024.0
        index += 1
    if index == 0:
        return f"{int(value)} {units[index]}"
    return f"{value:.1f} {units[index]}"


def relative_time(timestamp: float | None, *, now: float | None = None) -> str:
    if not timestamp:
        return "未知时间"
    now = time.time() if now is None else now
    delta = max(0, int(now - timestamp))
    if delta < 60:
        return "刚刚"
    if delta < 3600:
        return f"{delta // 60} 分钟前"
    if delta < 86400:
        return f"{delta // 3600} 小时前"
    return f"{delta // 86400} 天前"


def _unwrap_redirect_url(url: str) -> str:
    from urllib.parse import parse_qs, unquote, urlsplit

    raw = url.strip()
    try:
        parts = urlsplit(raw)
        qs = parse_qs(parts.query)
    except ValueError:
        return raw
    for key in ("u", "url", "target", "redirect", "redirect_url", "dest", "link"):
        vals = qs.get(key) or []
        for val in vals:
            candidate = val
            if candidate.startswith("http%3A") or candidate.startswith("http%3a"):
                candidate = unquote(candidate)
            if candidate.startswith(("https://", "http://")):
                return candidate
    return raw


def format_chat_for_telegram(text: str) -> str:
    """Clean Muse snapshot spacing and make numbered points breathe in Telegram."""
    import re

    if not text:
        return ""
    # Unwrap Muse redirect links both inside parentheses and as bare URLs.
    text = re.sub(
        r"https?://[^\s()\[\]，。；！？（）《》\"']+",
        lambda m: _unwrap_redirect_url(m.group(0)),
        text,
    )
    lines = [ln.strip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    # Put a blank line before every top-level numbered item (1. / 2. / 1、…).
    cleaned = re.sub(r"\n(?=\d{1,2}[.、)]\s*\S)", "\n\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    # Tidy spacing between Chinese text and parenthesised link targets: `标题 (url)`.
    cleaned = cleaned.replace("（ ", "（").replace(" ）", "）")
    return cleaned.strip()


def _find_split_point(text: str, limit: int) -> int:
    cut = limit
    for marker in ("\n\n", "\n", "。", "！", "？", ". ", " "):
        index = text.rfind(marker, 0, limit)
        if index >= max(64, limit // 2):
            cut = index + len(marker)
            break
    # Never split a URL in half; break just before it (or right after its end).
    url_start = max(text.rfind("https://", 0, cut), text.rfind("http://", 0, cut))
    if url_start > 0:
        url_end = url_start
        while url_end < len(text) and not text[url_end].isspace() and text[url_end] not in ")]）】":
            url_end += 1
        if url_end > cut:
            if url_start >= limit // 4:
                return url_start
            if url_end <= limit + 120:
                return url_end
    return cut


def split_message(text: str, limit: int = TELEGRAM_MAX_MESSAGE - 196) -> list[str]:
    """Split plain text into Telegram-sized chunks without cutting mid-word when possible."""

    if not text:
        return [""]
    remaining = text
    chunks: list[str] = []
    while len(remaining) > limit:
        cut = _find_split_point(remaining, limit)
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks or [""]


def format_welcome() -> str:
    return (
        "👋 <b>Muse2API Telegram Bot</b>\n\n"
        "直接发文字即可对话；发送带说明的图片、视频、音频或文档即可做参考生成。\n"
        "输入 <code>/</code> 可查看全部命令，或点下面的菜单。\n\n"
        "🎨 <b>常用方式</b>\n"
        "• 图片：<code>/img 画面描述，竖屏</code>\n"
        "• 视频：<code>/vid 画面动作，10秒，9:16</code>\n"
        "• 参考图：直接发送图片并附上修改要求\n"
        "• 看图问答：发送图片，说明写 <code>/ask 这张图里是什么？</code>\n"
        "• 群聊：用 <code>/ask 问题</code>、@Bot 或回复 Bot；请勿在群内发送 Cookie。\n"
    )


def format_help(*, allowed_user_ids_count: int, max_history: int, max_concurrent_tasks: int = 2) -> str:
    auth_note = "私聊仅限白名单用户。" if allowed_user_ids_count else "当前私聊未限制用户。"
    return (
        "📖 <b>使用说明</b>\n\n"
        "<b>对话</b>\n"
        "• 直接发送文字，默认使用 muse-spark 流式回复。\n"
        "• <code>/clear</code> 清空当前会话上下文。\n"
        "• <code>/system 你的设定</code> 设置系统提示词；<code>/system reset</code> 恢复默认。\n"
        "• <code>/ask 问题</code> 为独立单轮提问（不带历史、不写上下文），也可配图片做看图问答。\n"
        "• 直接发文字或回复 Bot 是多轮对话（携带本话题上下文），<code>/clear</code> 清空。\n\n"
        "<b>图片</b>\n"
        "• <code>/img 描述</code> 全新生成；生图使用异步任务并自动重试。\n"
        "• 直接给图片配说明即编辑图片；明显的问题会自动走看图对话。\n"
        "• 画幅可选 1:1、4:3、3:4、16:9、9:16，也可在描述里写“竖屏/横屏”等提示。\n"
        "• 参考图可用 <code>[图1]</code> 或 <code>@Image1</code> 指代附件（单张也可），系统会自动直出不反问。\n\n"
        "<b>视频</b>\n"
        "• <code>/vid 描述，10秒，9:16</code>；支持 4–30 秒和 21:9、16:9、4:3、1:1、3:4、9:16。\n"
        "• 参考视频可以设置“编辑”或“续拍”；提示词里也支持 "
        "<code>@Video1</code>、<code>@Image1</code>、<code>@Audio1</code>。\n"
        "• 无说明的图片默认修图，无说明的视频/音频默认生成视频。\n\n"
        "<b>参考素材</b>\n"
        "• 支持图片、视频、音频和 PDF/Word 文档；最多 10 个，总大小以部署配置为准。\n"
        "• 私聊可直接发相册（最多 10 项），Bot 会合并为一次请求。\n\n"
        "<b>任务与设置</b>\n"
        "• <code>/jobs</code> 查看最近任务，<code>/settings</code> 调整画幅、时长和参考视频模式。\n"
        "• <code>/status</code> 查看 Muse2API 状态，<code>/id</code> 查看自己的 Telegram ID。\n"
        f"• 当前上下文最多保留最近 {max_history} 条消息；设置以菜单显示为准。\n\n"
        "<b>群聊与权限</b>\n"
        "• 在获准使用的群中发送 <code>/ask 问题</code>、@Bot 或回复 Bot。对话历史按成员分开，回复全群可见。\n"
        "• 群内的系统提示词、设置、清空全群上下文、任务列表和状态仅限授权管理员操作。\n"
        "• <code>/cookies</code> 等账号管理操作只允许指定管理员私聊使用，切勿在群里发送 Cookie；"
        "<code>/cookies test</code> 可实测 Cookie 有效性。\n"
        f"• 问答、看图、生图和视频共用 {max_concurrent_tasks} 个并发名额。\n\n"
        f"{auth_note}"
    )


def format_settings(chat: ChatSettings, *, max_history: int) -> str:
    mode_label = VIDEO_MODE_LABELS.get(chat.video_mode, chat.video_mode)
    return (
        "⚙️ <b>当前会话设置</b>\n\n"
        f"🖼 图片画幅：<b>{escape_html(chat.image_ratio)}</b>\n"
        f"🎬 视频画幅：<b>{escape_html(chat.video_ratio)}</b>\n"
        f"⏱ 视频时长：<b>{chat.video_duration} 秒</b>\n"
        f"🎞 参考视频模式：<b>{escape_html(mode_label)}</b>\n"
        f"🧠 上下文：最近 <b>{max_history}</b> 条消息\n\n"
        "描述里的“竖屏/横屏/16:9/10秒”等提示会覆盖这里的默认值。\n"
        "“编辑/续拍”仅在附带了参考视频时生效。"
    )


def format_job(job: dict, *, now: float | None = None) -> str:
    status = str(job.get("status") or "")
    icon = JOB_STATUS_ICONS.get(status, "•")
    label = JOB_STATUS_LABELS.get(status, status or "未知")
    kind = "🎬 视频" if job.get("kind") == JOB_KIND_VIDEO else "🖼 图片"
    prompt = truncate(str(job.get("prompt") or ""), 160)
    lines = [
        f"{icon} <b>{escape_html(label)}</b> · <code>{escape_html(job.get('id', ''))}</code>",
        f"{kind} · {escape_html(relative_time(job.get('created_at'), now=now))}",
    ]
    if status == JOB_STATUS_PROCESSING and job.get("progress") is not None:
        lines.append(f"进度：{int(job.get('progress') or 0)}%")
    if prompt:
        lines.append(f"提示：{escape_html(prompt)}")
    if job.get("status") == JOB_STATUS_COMPLETED:
        if job.get("delivered"):
            lines.append("已发送到聊天。")
        else:
            lines.append("已生成，但未通过 Telegram 上传（通常是大文件限制）。")
    if status == JOB_STATUS_FAILED and job.get("error"):
        lines.append(f"错误：{escape_html(truncate(str(job['error']), 260))}")
    return "\n".join(lines)


def format_jobs_list(jobs: list[dict], *, now: float | None = None) -> str:
    if not jobs:
        return "📋 <b>任务列表</b>\n\n当前还没有任务。发送 <code>/img</code> 或 <code>/vid</code> 开始。"
    lines = ["📋 <b>最近任务</b>", ""]
    for job in jobs:
        status = str(job.get("status") or "")
        icon = JOB_STATUS_ICONS.get(status, "•")
        label = JOB_STATUS_LABELS.get(status, status or "未知")
        kind = "视频" if job.get("kind") == JOB_KIND_VIDEO else "图片"
        prompt = truncate(" ".join(str(job.get("prompt") or "").split()), 70)
        delivered_note = ""
        if status == JOB_STATUS_COMPLETED and not job.get("delivered"):
            delivered_note = " · 未上传"
        lines.append(
            f"{icon} <code>{escape_html(job.get('id', ''))}</code> · {kind} · {escape_html(label)}"
            f" · {escape_html(relative_time(job.get('created_at'), now=now))}{delivered_note}"
        )
        if prompt:
            lines.append(f"   {escape_html(prompt)}")
    lines.append("")
    lines.append("生成节点：Muse2API。失败的视频不会自动重新提交，以免重复消耗额度。")
    return "\n".join(lines)


def format_queue_ack(job_id: str, kind: str) -> str:
    label = "视频" if kind == JOB_KIND_VIDEO else "图片"
    return (
        f"⏳ {label}任务已创建：<code>{escape_html(job_id)}</code>\n"
        "正在排队提交，完成后会自动发送到本聊天。可用 /jobs 查看状态。"
    )


def format_media_too_large(limit_bytes: int, actual_bytes: int | None = None) -> str:
    actual = f"（文件 {human_size(actual_bytes)}）" if actual_bytes else ""
    return (
        f"文件超过当前 Telegram 上传限制 {human_size(limit_bytes)}{actual}，无法直接发送。\n"
        "可在 Muse2API 管理面板的媒体库下载；如需大文件直传，请部署本地 Telegram Bot API 并设置 "
        "TELEGRAM_LOCAL_MODE=true。"
    )
