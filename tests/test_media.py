from __future__ import annotations

import base64
from pathlib import Path

import pytest

from muse2api_bot.media import (
    MediaPreparationError,
    UnsupportedMediaError,
    build_reference_payload,
    classify_media,
    new_job_id,
)


@pytest.mark.parametrize(
    ("mime", "name", "expected"),
    [
        ("image/jpeg", "a.jpg", ("image", ".jpg", "image/jpeg")),
        ("image/png", None, ("image", ".png", "image/png")),
        ("image/jpg", "a.JPEG", ("image", ".jpg", "image/jpeg")),
        ("video/quicktime", "a.mov", ("video", ".mov", "video/quicktime")),
        ("audio/mp4", "a.m4a", ("audio", ".m4a", "audio/mp4")),
        (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "a.docx",
            (
                "file",
                ".docx",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ),
        ),
        ("application/octet-stream", "photo.webp", ("image", ".webp", "image/webp")),
    ],
)
def test_classify_media(mime: str, name: str | None, expected: tuple[str, str, str]) -> None:
    assert classify_media(mime, name) == expected


def test_classify_media_accepts_extension_only() -> None:
    assert classify_media("", "audio.flac") == ("audio", ".flac", "audio/flac")
    assert classify_media("", "clip.mp4") == ("video", ".mp4", "video/mp4")


def test_unsupported_media() -> None:
    with pytest.raises(UnsupportedMediaError):
        classify_media("image/tiff", "x.tiff")
    with pytest.raises(UnsupportedMediaError):
        classify_media("application/zip", "x.zip")


def test_new_job_id_prefix() -> None:
    assert new_job_id("image").startswith("img_")
    assert new_job_id("video").startswith("vid_")


@pytest.mark.asyncio
async def test_build_reference_payload(tmp_path: Path) -> None:
    image = tmp_path / "001.png"
    audio = tmp_path / "002.mp3"
    image.write_bytes(b"png-data")
    audio.write_bytes(b"mp3-data")
    refs = [
        {"kind": "image", "path": "001.png", "mime": "image/png"},
        {"kind": "audio", "path": "002.mp3", "mime": "audio/mpeg"},
    ]
    payload = await build_reference_payload(refs, data_dir=tmp_path)
    assert set(payload) == {"images", "audios"}
    assert payload["images"][0] == "data:image/png;base64," + base64.b64encode(b"png-data").decode()
    assert payload["audios"][0].startswith("data:audio/mpeg;base64,")


@pytest.mark.asyncio
async def test_missing_reference_is_reported(tmp_path: Path) -> None:
    with pytest.raises(MediaPreparationError):
        await build_reference_payload(
            [{"kind": "image", "path": "missing.png", "mime": "image/png"}],
            data_dir=tmp_path,
        )
