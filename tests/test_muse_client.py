from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from muse2api_bot.muse_client import (
    MediaTooLargeError,
    MuseAPIError,
    MuseClient,
)


def make_client(handler, *, api_base: str = "https://api.example.com/v1") -> MuseClient:
    return MuseClient(
        api_base,
        "m2a_test_secret",
        transport=httpx.MockTransport(handler),
        retry_backoff_seconds=0,
    )


@pytest.mark.asyncio
async def test_health_and_models_use_deployment_root() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/readyz":
            return httpx.Response(200, json={"status": "ready", "accounts": 2})
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "muse-spark"}]})
        return httpx.Response(404, json={"detail": "missing"})

    client = make_client(handler)
    try:
        assert (await client.healthz())["status"] == "ok"
        assert (await client.readyz())["accounts"] == 2
        assert (await client.list_models())[0]["id"] == "muse-spark"
        assert seen == ["/healthz", "/readyz", "/v1/models"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_admin_account_import_methods() -> None:
    seen: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get("Authorization")))
        if request.method == "GET" and request.url.path == "/admin/accounts":
            return httpx.Response(
                200,
                json={"accounts": [{"id": "a1", "label": "main"}], "stats": {}},
            )
        if request.method == "POST" and request.url.path == "/admin/accounts":
            payload = json.loads(request.content)
            assert payload["label"] == "main"
            assert payload["cookies"] == {"hatch_sess": "sess"}
            assert payload["expires"] == {"hatch_sess": 1900000000}
            return httpx.Response(
                200,
                json={"added": [{"id": "a1", "label": "main"}], "warning": ""},
            )
        if request.url.path == "/admin/accounts/a1/cookies":
            payload = json.loads(request.content)
            assert payload["cookies"] == {"hatch_sess": "sess2"}
            assert payload["expires"] == {}
            return httpx.Response(200, json={"ok": True, "id": "a1", "cookie_count": 1})
        if request.url.path == "/admin/accounts/a1/test":
            return httpx.Response(200, json={"ok": True, "message": "会话有效"})
        return httpx.Response(404, json={"detail": "missing"})

    client = make_client(handler)
    try:
        accounts = await client.list_accounts()
        assert accounts[0]["id"] == "a1"

        added = await client.add_account(
            label="main",
            cookies={"hatch_sess": "sess"},
            expires={"hatch_sess": 1900000000},
        )
        assert added["added"][0]["id"] == "a1"

        updated = await client.update_account_cookies(
            "a1",
            cookies={"hatch_sess": "sess2"},
        )
        assert updated["ok"] is True

        tested = await client.test_account("a1")
        assert tested["ok"] is True

        assert [path for _, path, _ in seen] == [
            "/admin/accounts",
            "/admin/accounts",
            "/admin/accounts/a1/cookies",
            "/admin/accounts/a1/test",
        ]
        assert all(auth == "Bearer m2a_test_secret" for _, _, auth in seen)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_create_image_task_is_idempotent_on_503() -> None:
    seen_headers: list[str | None] = []
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        seen_headers.append(request.headers.get("Idempotency-Key"))
        assert request.url.path == "/v1/images/tasks"
        assert request.headers["Authorization"] == "Bearer m2a_test_secret"
        if calls == 1:
            return httpx.Response(503, json={"detail": "overloaded"})
        payload = json.loads(request.content)
        assert payload["prompt"] == "cat"
        return httpx.Response(202, json={"id": "task_img_1", "status": "queued"})

    client = make_client(handler)
    try:
        result = await client.create_image_task(
            {"model": "muse-image-2.0", "prompt": "cat", "response_format": "url"},
            idempotency_key="muse-tg-img_1",
        )
        assert result["id"] == "task_img_1"
        assert calls == 2
        assert seen_headers == ["muse-tg-img_1", "muse-tg-img_1"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_video_create_and_poll() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.method == "POST":
            payload = json.loads(request.content)
            assert payload["duration"] == 20
            assert payload["aspect_ratio"] == "9:16"
            assert payload["video_mode"] == "extend"
            return httpx.Response(200, json={"id": "task_vid_1", "status": "queued"})
        return httpx.Response(
            200,
            json={"id": "task_vid_1", "status": "completed", "result": {"url": "/v1/media/v.mp4"}},
        )

    client = make_client(handler)
    try:
        created = await client.create_video_task(
            {
                "model": "muse-video-2.0",
                "prompt": "waves",
                "duration": 20,
                "aspect_ratio": "9:16",
                "video_mode": "extend",
            }
        )
        assert created["id"] == "task_vid_1"
        task = await client.get_video_task("task_vid_1")
        assert task["status"] == "completed"
        assert task["result"]["url"] == "/v1/media/v.mp4"
        assert seen == ["/v1/videos", "/v1/videos/task_vid_1"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_set_account_enabled_patches_admin_endpoint() -> None:
    seen: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"ok": True})

    client = make_client(handler)
    try:
        await client.set_account_enabled("abc123", False)
        await client.set_account_enabled("abc123", True)
    finally:
        await client.close()
    assert seen == [
        ("PATCH", "/admin/accounts/abc123", {"enabled": False}),
        ("PATCH", "/admin/accounts/abc123", {"enabled": True}),
    ]


@pytest.mark.asyncio
async def test_delete_account_calls_delete_endpoint() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json={"deleted": True, "id": "abc"})

    client = make_client(handler)
    try:
        res = await client.delete_account("abc")
        assert res["deleted"] is True
    finally:
        await client.close()
    assert seen == [("DELETE", "/admin/accounts/abc")]


@pytest.mark.asyncio
async def test_stream_chat_parses_sse() -> None:
    sse = (
        b'data: {"choices":[{"delta":{"content":"\xe4\xbd\xa0"}}]}\n\n'
        b'data: {"choices":[{"delta":{"content":"\xe5\xa5\xbd"}}]}\n\n'
        b"data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        payload = json.loads(request.content)
        assert payload["stream"] is True
        assert request.headers["Accept"] == "text/event-stream"
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=sse,
        )

    client = make_client(handler)
    try:
        chunks: list[str] = []
        async for chunk in client.stream_chat([{"role": "user", "content": "hi"}], model="muse-spark"):
            chunks.append(chunk)
        assert chunks == ["你", "好"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_stream_chat_accepts_plain_json_fallback() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={"choices": [{"message": {"role": "assistant", "content": [{"type": "text", "text": "fallback"}]}}]},
        )

    client = make_client(handler)
    try:
        chunks = [chunk async for chunk in client.stream_chat([{"role": "user", "content": "hi"}], model="muse-spark")]
        assert chunks == ["fallback"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_api_error_is_user_friendly_and_does_not_leak_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "invalid api key"})

    client = make_client(handler)
    try:
        with pytest.raises(MuseAPIError) as exc_info:
            await client.healthz()
        error = exc_info.value
        assert error.status_code == 401
        assert "鉴权失败" in error.user_message()
        assert "m2a_test_secret" not in error.user_message()
        assert "Authorization" not in str(error)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_download_media_and_limit(tmp_path: Path) -> None:
    data = b"0123456789"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/media/pic.webp":
            return httpx.Response(
                200,
                content=data,
                headers={"content-type": "image/webp", "content-length": str(len(data))},
            )
        if request.url.path == "/v1/videos/task_v/content":
            return httpx.Response(200, content=b"video", headers={"content-type": "video/mp4"})
        return httpx.Response(404, json={"detail": "missing"})

    client = make_client(handler)
    try:
        destination = tmp_path / "pic.webp"
        result = await client.download_media("/v1/media/pic.webp", destination, max_bytes=100)
        assert result.size == len(data)
        assert result.content_type == "image/webp"
        assert destination.read_bytes() == data

        too_small = tmp_path / "small.webp"
        with pytest.raises(MediaTooLargeError) as exc_info:
            await client.download_media("/v1/media/pic.webp", too_small, max_bytes=5)
        assert exc_info.value.limit_bytes == 5
        assert not too_small.exists()

        video_dest = tmp_path / "video.mp4"
        video = await client.download_video_content("task_v", video_dest, max_bytes=100)
        assert video.size == 5
        assert video_dest.read_bytes() == b"video"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_media_url_normalization_and_public_link() -> None:
    client = MuseClient("https://muse.example.com/v1", "key")
    try:
        assert (
            client.normalize_media_url("https://public.example/v1/media/x.webp")
            == "https://muse.example.com/v1/media/x.webp"
        )
        assert client.normalize_media_url("/v1/media/x.webp") == "https://muse.example.com/v1/media/x.webp"
        assert (
            client.public_media_url("https://muse.example.com/v1/media/x.webp", "https://cdn.example.com")
            == "https://cdn.example.com/v1/media/x.webp"
        )
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_complete_chat_uses_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "hello"}}]},
        )

    client = make_client(handler)
    try:
        assert await client.complete_chat([{"role": "user", "content": "hi"}], model="muse-spark") == "hello"
    finally:
        await client.close()
