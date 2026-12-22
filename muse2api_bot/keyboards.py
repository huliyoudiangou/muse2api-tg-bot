"""Inline keyboards for the bot."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .constants import (
    IMAGE_RATIOS,
    VIDEO_DURATIONS,
    VIDEO_MODE_LABELS,
    VIDEO_MODES,
    VIDEO_RATIOS,
)
from .models import ChatSettings


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎨 生图", callback_data="quick:img"),
                InlineKeyboardButton(text="🎬 生视频", callback_data="quick:vid"),
            ],
            [
                InlineKeyboardButton(text="🖼 修图 / 图生视频", callback_data="quick:edit"),
                InlineKeyboardButton(text="💬 看图问答", callback_data="quick:ask"),
            ],
            [
                InlineKeyboardButton(text="⚙️ 设置", callback_data="menu:settings"),
                InlineKeyboardButton(text="📋 任务", callback_data="menu:jobs"),
            ],
            [
                InlineKeyboardButton(text="🧹 清空上下文", callback_data="menu:clear"),
                InlineKeyboardButton(text="📖 使用说明", callback_data="menu:help"),
            ],
            [
                InlineKeyboardButton(text="✖️ 关闭菜单", callback_data="menu:close"),
            ],
        ]
    )


def help_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔙 返回菜单", callback_data="menu:home"),
                InlineKeyboardButton(text="✖️ 关闭", callback_data="menu:close"),
            ]
        ]
    )


def jobs_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 刷新", callback_data="jobs:refresh"),
                InlineKeyboardButton(text="🔙 返回菜单", callback_data="menu:home"),
            ],
            [InlineKeyboardButton(text="✖️ 关闭", callback_data="menu:close")],
        ]
    )


def settings_keyboard(chat: ChatSettings) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []

    rows.append([InlineKeyboardButton(text="🖼 图片画幅", callback_data="settings:noop")])
    image_buttons = [
        InlineKeyboardButton(
            text=("✅ " if ratio == chat.image_ratio else "") + ratio,
            callback_data=f"set:ir:{ratio}",
        )
        for ratio in IMAGE_RATIOS
    ]
    rows.extend([image_buttons[:3], image_buttons[3:]])

    rows.append([InlineKeyboardButton(text="🎬 视频画幅", callback_data="settings:noop")])
    video_buttons = [
        InlineKeyboardButton(
            text=("✅ " if ratio == chat.video_ratio else "") + ratio,
            callback_data=f"set:vr:{ratio}",
        )
        for ratio in VIDEO_RATIOS
    ]
    rows.extend([video_buttons[:3], video_buttons[3:]])

    rows.append([InlineKeyboardButton(text="⏱ 视频时长（秒）", callback_data="settings:noop")])
    duration_buttons = [
        InlineKeyboardButton(
            text=("✅ " if duration == chat.video_duration else "") + str(duration),
            callback_data=f"set:vd:{duration}",
        )
        for duration in VIDEO_DURATIONS
    ]
    rows.extend([duration_buttons[:4], duration_buttons[4:]])

    rows.append([InlineKeyboardButton(text="🎞 参考视频模式", callback_data="settings:noop")])
    mode_buttons = [
        InlineKeyboardButton(
            text=("✅ " if mode == chat.video_mode else "") + VIDEO_MODE_LABELS[mode],
            callback_data=f"set:vm:{mode}",
        )
        for mode in VIDEO_MODES
    ]
    rows.append(mode_buttons)

    rows.append(
        [
            InlineKeyboardButton(text="🔙 返回菜单", callback_data="menu:home"),
            InlineKeyboardButton(text="✖️ 关闭", callback_data="menu:close"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)
