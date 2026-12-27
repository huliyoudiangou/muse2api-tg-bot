"""Async client for the Muse2API v1.6.x HTTP surface."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

logger = logging.getLogger(__name__)

_TRANSIENT_STATUSES = {429, 500, 502, 503, 504}
_DEFAULT_RETRY_AFTER = 2.0


class MuseAPIError(RuntimeError):
    """A Muse2API request failed.

    ``detail`` is the upstream error message, kept separate so the bot can
    present a concise explanation without leaking request headers.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        detail: str = "",
        retryable: bool = False,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.detail = detail
        self.retryable = retryable
        self.retry_after = retry_after

    def user_message(self) -> str:
        detail = " ".join(self.detail.split()) if self.detail else ""
        if len(detail) > 360:
            detail = detail[:357] + "…"
        if self.status_code in {401, 403}:
            return "Muse2API 鉴权失败，请检查 API Key 是否正确、服务是否已就绪。"
        if self.status_code == 404:
            return f"Muse2API 找不到任务或接口{f'：{detail}' if detail else '。'}"
        if self.status_code == 429:
            return f"Muse2API 当前队列已满或触发限流，请稍后重试{f'：{detail}' if detail else '。'}"
        if self.status_code == 409:
            return f"Muse2API 拒绝重复请求或存在冲突{f'：{detail}' if detail else '。'}"
        if self.status_code in {400, 422}:
            return f"请求被 Muse2API 拒绝{f'：{detail}' if detail else '。'}"
        if self.status_code is not None and self.status_code >= 500:
            return f"Muse2API 服务暂时不可用（HTTP {self.status_code}）{f'：{detail}' if detail else '。'}"
        if detail:
            return detail
        return self.message


class MediaTooLargeError(RuntimeError):
    def __init__(self, limit_bytes: int, actual_bytes: int | None = None) -> None:
        super().__init__("媒体文件超过允许大小")
        self.limit_bytes = limit_bytes
        self.actual_bytes = actual_bytes


class MediaDownloadError(RuntimeError):
    pass


class SnapshotText(str):
    """Full replacement text for a streamed answer (not an append-only delta)."""


@dataclass(frozen=True, slots=True)
class DownloadResult:
    size: int
    content_type: str
    final_url: str


def _json_detail(payload: Any) -> str:
    if isinstance(payload, Mapping):
        detail = payload.get("detail")
        if detail is None:
            detail = payload.get("error")
        if detail is None:
            detail = payload.get("message")
        if isinstance(detail, (dict, list)):
            return json.dumps(detail, ensure_ascii=False)[:1000]
        if detail is not None:
            return str(detail)[:1000]
    if isinstance(payload, (dict, list)):
        return json.dumps(payload, ensure_ascii=False)[:1000]
    return ""


def _extract_content(message: Mapping[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, Mapping):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return ""


class MuseClient:
    def __init__(
        self,
        api_base: str,
        api_key: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_backoff_seconds: float = 1.0,
    ) -> None:
        self.api_base = api_base.rstrip("/")
        self.api_root = self.api_base[:-3] if self.api_base.endswith("/v1") else self.api_base
        self._api_key = api_key
        self._retry_backoff = max(0.0, retry_backoff_seconds)
        self._headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": "muse2api-tg-bot/2.x",
        }
        self._client = httpx.AsyncClient(
            transport=transport,
            follow_redirects=True,
            trust_env=False,
            timeout=httpx.Timeout(connect=10.0, read=300.0, write=300.0, pool=10.0),
        )

    async def close(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------------
    # Request plumbing
    # ------------------------------------------------------------------
    def _url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        if path.startswith("/"):
            # All endpoints are rooted at the deployment origin: health routes
            # are /healthz and model routes already carry their /v1 prefix.
            return f"{self.api_root}{path}"
        return f"{self.api_base}/{path}"

    def _retry_after(self, response: httpx.Response) -> float | None:
        value = response.headers.get("Retry-After")
        if not value:
            return None
        try:
            return max(0.0, min(float(value), 60.0))
        except ValueError:
            return None

    def _response_error(self, response: httpx.Response) -> MuseAPIError:
        payload: Any = None
        try:
            payload = response.json()
        except ValueError:
            payload = response.text[:1000]
        detail = _json_detail(payload) if not isinstance(payload, str) else payload[:1000]
        error = MuseAPIError(
            f"Muse2API 请求失败（HTTP {response.status_code}）",
            status_code=response.status_code,
            detail=detail.strip(),
            retryable=response.status_code in _TRANSIENT_STATUSES,
            retry_after=self._retry_after(response),
        )
        return error

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: Mapping[str, Any] | None = None,
        extra_headers: Mapping[str, str] | None = None,
        retries: int = 0,
        retry_statuses: set[int] | None = None,
        idempotent: bool = False,
        timeout: float | None = None,
    ) -> Any:
        retry_statuses = _TRANSIENT_STATUSES if retry_statuses is None else retry_statuses
        headers = dict(self._headers)
        if extra_headers:
            headers.update(extra_headers)
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        request_timeout = httpx.Timeout(
            connect=10.0,
            read=float(timeout or 300.0),
            write=300.0,
            pool=10.0,
        )
        last_error: MuseAPIError | None = None
        for attempt in range(retries + 1):
            try:
                response = await self._client.request(
                    method,
                    self._url(path),
                    headers=headers,
                    json=json_body,
                    timeout=request_timeout,
                )
            except httpx.TransportError as exc:
                # A GET or idempotent create/retry is safe. For a non-idempotent
                # POST, only retry when no request could have reached the server.
                safe_transport_retry = idempotent or isinstance(
                    exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
                )
                if attempt < retries and safe_transport_retry:
                    await self._sleep(attempt)
                    continue
                last_error = MuseAPIError(
                    "无法连接 Muse2API",
                    detail=f"{type(exc).__name__}: {exc}",
                    retryable=True,
                )
                if attempt < retries and not safe_transport_retry:
                    break
                raise last_error from exc

            if response.status_code >= 400:
                error = self._response_error(response)
                last_error = error
                if attempt < retries and response.status_code in retry_statuses:
                    await self._sleep(attempt, error.retry_after)
                    continue
                raise error

            try:
                return response.json()
            except ValueError as exc:
                raise MuseAPIError(
                    "Muse2API 返回了无法解析的 JSON",
                    status_code=response.status_code,
                ) from exc

        if last_error is not None:
            raise last_error
        raise MuseAPIError("Muse2API 请求失败")

    async def _sleep(self, attempt: int, retry_after: float | None = None) -> None:
        if retry_after is not None:
            delay = min(60.0, max(0.0, retry_after))
        elif self._retry_backoff <= 0:
            delay = 0
        else:
            delay = min(10.0, self._retry_backoff * (2**attempt))
        if delay:
            await asyncio.sleep(delay)

    async def _json(self, method: str, path: str, **kwargs: Any) -> Any:
        return await self._request_json(method, path, **kwargs)

    # ------------------------------------------------------------------
    # Health, models and account state
    # ------------------------------------------------------------------
    async def healthz(self) -> dict[str, Any]:
        data = await self._request_json("GET", "/healthz", retries=1)
        if not isinstance(data, dict):
            raise MuseAPIError("Muse2API 健康检查返回格式异常")
        return data

    async def readyz(self) -> dict[str, Any]:
        data = await self._request_json("GET", "/readyz", retries=1)
        if not isinstance(data, dict):
            raise MuseAPIError("Muse2API 就绪检查返回格式异常")
        return data

    async def list_models(self) -> list[dict[str, Any]]:
        data = await self._request_json("GET", "/v1/models", retries=2)
        models = data.get("data") if isinstance(data, dict) else None
        if not isinstance(models, list):
            raise MuseAPIError("Muse2API 模型列表格式异常")
        return models

    # ------------------------------------------------------------------
    # Account administration (shared admin key)
    # ------------------------------------------------------------------
    async def list_accounts(self) -> list[dict[str, Any]]:
        data = await self._request_json("GET", "/admin/accounts", retries=1, idempotent=True)
        accounts = data.get("accounts") if isinstance(data, dict) else None
        if not isinstance(accounts, list):
            raise MuseAPIError("Muse2API 账号列表格式异常")
        return accounts

    @staticmethod
    def _cookie_expires(expires: Mapping[str, Any] | None) -> dict[str, int]:
        cleaned: dict[str, int] = {}
        for name, value in (expires or {}).items():
            try:
                timestamp = int(value)
            except (TypeError, ValueError):
                continue
            if timestamp > 0:
                cleaned[str(name)] = timestamp
        return cleaned

    async def add_account(
        self,
        *,
        label: str,
        cookies: Mapping[str, str],
        expires: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = {
            "label": label,
            "cookies": {str(name): str(value) for name, value in cookies.items()},
            "expires": self._cookie_expires(expires),
        }
        data = await self._request_json(
            "POST",
            "/admin/accounts",
            json_body=payload,
            retries=0,
            timeout=60.0,
        )
        if not isinstance(data, dict) or not data.get("added"):
            raise MuseAPIError("Muse2API 导入账号未返回结果", detail=str(data)[:500])
        return data

    async def update_account_cookies(
        self,
        account_id: str,
        *,
        cookies: Mapping[str, str],
        expires: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = {
            "cookies": {str(name): str(value) for name, value in cookies.items()},
            "expires": self._cookie_expires(expires),
        }
        data = await self._request_json(
            "POST",
            f"/admin/accounts/{account_id}/cookies",
            json_body=payload,
            retries=0,
            timeout=60.0,
        )
        if not isinstance(data, dict) or not data.get("ok"):
            raise MuseAPIError("Muse2API 更新账号 Cookie 未返回成功", detail=str(data)[:500])
        return data

    async def delete_account(self, account_id: str) -> dict[str, Any]:
        data = await self._request_json(
            "DELETE",
            f"/admin/accounts/{account_id}",
            retries=0,
            timeout=30.0,
        )
        if not isinstance(data, dict):
            raise MuseAPIError("Muse2API 删除账号返回异常")
        return data

    async def set_account_enabled(self, account_id: str, enabled: bool) -> dict[str, Any]:
        data = await self._request_json(
            "PATCH",
            f"/admin/accounts/{account_id}",
            json_body={"enabled": bool(enabled)},
            retries=0,
            timeout=30.0,
        )
        if not isinstance(data, dict):
            raise MuseAPIError("Muse2API 修改账号启停状态返回异常")
        return data

    async def test_account(self, account_id: str, *, timeout: float = 300.0) -> dict[str, Any]:
        data = await self._request_json(
            "POST",
            f"/admin/accounts/{account_id}/test",
            retries=0,
            timeout=timeout,
        )
        if not isinstance(data, dict):
            raise MuseAPIError("Muse2API 账号测试返回格式异常")
        return data

    # ------------------------------------------------------------------
    # Image tasks (v1.6 async task API)
    # ------------------------------------------------------------------
    async def create_image_task(
        self,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        data = await self._request_json(
            "POST",
            "/v1/images/tasks",
            json_body=payload,
            extra_headers={"Idempotency-Key": idempotency_key},
            retries=3,
            idempotent=True,
            timeout=300.0,
        )
        if not isinstance(data, dict) or not data.get("id"):
            raise MuseAPIError("Muse2API 创建图片任务未返回任务 ID", detail=str(data)[:500])
        return data

    async def get_image_task(self, remote_id: str) -> dict[str, Any]:
        data = await self._request_json("GET", f"/v1/images/tasks/{remote_id}", retries=3, idempotent=True)
        if not isinstance(data, dict):
            raise MuseAPIError("Muse2API 图片任务状态格式异常")
        return data

    # ------------------------------------------------------------------
    # Video tasks
    # ------------------------------------------------------------------
    async def create_video_task(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        data = await self._request_json(
            "POST",
            "/v1/videos",
            json_body=payload,
            retries=2,
            retry_statuses={429, 502, 503, 504},
            timeout=300.0,
        )
        if not isinstance(data, dict) or not data.get("id"):
            raise MuseAPIError("Muse2API 创建视频任务未返回任务 ID", detail=str(data)[:500])
        return data

    async def get_video_task(self, remote_id: str) -> dict[str, Any]:
        data = await self._request_json("GET", f"/v1/videos/{remote_id}", retries=3, idempotent=True)
        if not isinstance(data, dict):
            raise MuseAPIError("Muse2API 视频任务状态格式异常")
        return data

    # ------------------------------------------------------------------
    # Chat / vision (SSE streaming)
    # ------------------------------------------------------------------
    async def stream_chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str,
        timeout: float = 600.0,
    ) -> AsyncIterator[str]:
        headers = dict(self._headers)
        headers["Accept"] = "text/event-stream"
        headers["Content-Type"] = "application/json"
        # Give the server deadline room to emit its own error frame before
        # the HTTP read timeout fires.
        request_timeout = httpx.Timeout(connect=10.0, read=float(timeout) + 30.0, write=60.0, pool=10.0)
        payload = {
            "model": model,
            "messages": messages,
            "stream": True,
            "timeout": int(timeout),
        }
        try:
            async with self._client.stream(
                "POST",
                self._url("/v1/chat/completions"),
                headers=headers,
                json=payload,
                timeout=request_timeout,
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise self._response_error(response)
                content_type = response.headers.get("content-type", "").lower()
                if "text/event-stream" not in content_type:
                    body = await response.aread()
                    try:
                        data = json.loads(body.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError) as exc:
                        raise MuseAPIError("Muse2API 对话返回格式异常") from exc
                    choices = data.get("choices") if isinstance(data, dict) else None
                    if not choices:
                        raise MuseAPIError("Muse2API 对话响应缺少内容")
                    content = _extract_content(choices[0].get("message") or {})
                    if content:
                        yield content
                    return

                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    body = line[5:].strip()
                    if body == "[DONE]":
                        break
                    try:
                        event = json.loads(body)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if event.get("error"):
                        detail = _json_detail(event)
                        raise MuseAPIError("Muse2API 流式对话返回错误", detail=detail or body[:500])
                    choices = event.get("choices")
                    if not isinstance(choices, list) or not choices:
                        continue
                    choice = choices[0] if isinstance(choices[0], dict) else {}
                    delta = choice.get("delta")
                    if not isinstance(delta, dict):
                        continue
                    content = delta.get("content")
                    if isinstance(content, list):
                        text = "".join(str(item.get("text") or "") for item in content if isinstance(item, dict))
                    else:
                        text = str(content or "")
                    if text:
                        yield SnapshotText(text) if event.get("snapshot") else text
        except httpx.TransportError as exc:
            raise MuseAPIError(
                "Muse2API 流式对话连接中断",
                detail=f"{type(exc).__name__}: {exc}",
                retryable=True,
            ) from exc

    async def complete_chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str,
        timeout: float = 300.0,
    ) -> str:
        payload = {"model": model, "messages": messages, "stream": False}
        data = await self._json(
            "POST",
            "/v1/chat/completions",
            json_body=payload,
            retries=1,
            timeout=timeout,
        )
        choices = data.get("choices") if isinstance(data, dict) else None
        if not choices:
            raise MuseAPIError("Muse2API 对话响应缺少内容")
        return _extract_content(choices[0].get("message") or {})

    # ------------------------------------------------------------------
    # Media download
    # ------------------------------------------------------------------
    def normalize_media_url(self, value: str) -> str:
        """Resolve a task media URL to the bot's internal Muse2API origin."""

        if not value:
            raise MediaDownloadError("任务没有返回媒体地址")
        stripped = value.strip()
        parts = urlsplit(stripped)
        if parts.scheme in {"http", "https"}:
            if parts.path.startswith("/v1/media/"):
                return urlunsplit(
                    (urlsplit(self.api_root).scheme, urlsplit(self.api_root).netloc, parts.path, parts.query, "")
                )
            return stripped
        if stripped.startswith("/v1/media/"):
            return f"{self.api_root}{stripped}"
        return urljoin(f"{self.api_root}/", stripped)

    def public_media_url(self, value: str, public_base: str) -> str:
        if not public_base:
            return ""
        try:
            parts = urlsplit(value)
        except ValueError:
            return ""
        path = parts.path if parts.path.startswith("/v1/media/") else ""
        if not path:
            # data[].url can already be absolute; only expose the media path.
            match = re.search(r"/v1/media/[^/?#]+$", value)
            if not match:
                return ""
            path = match.group(0)
        return f"{public_base.rstrip('/')}{path}"

    async def _download(
        self,
        url: str,
        destination: Path,
        *,
        max_bytes: int,
        timeout: float = 600.0,
    ) -> DownloadResult:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".part")
        total = 0
        content_type = ""
        try:
            async with self._client.stream(
                "GET",
                url,
                headers=self._headers,
                timeout=httpx.Timeout(connect=10.0, read=float(timeout), write=60.0, pool=10.0),
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise self._response_error(response)
                content_type = response.headers.get("content-type", "")
                length_header = response.headers.get("content-length")
                if length_header:
                    try:
                        declared = int(length_header)
                    except ValueError:
                        declared = None
                    if declared is not None and declared > max_bytes:
                        raise MediaTooLargeError(max_bytes, declared)
                with temporary.open("wb") as handle:
                    async for chunk in response.aiter_bytes():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise MediaTooLargeError(max_bytes, total)
                        handle.write(chunk)
            if total <= 0:
                raise MediaDownloadError("下载到的媒体文件为空")
            temporary.replace(destination)
            return DownloadResult(
                size=total,
                content_type=content_type,
                final_url=str(response.url),
            )
        except (MediaTooLargeError, MediaDownloadError, MuseAPIError):
            raise
        except httpx.TransportError as exc:
            raise MediaDownloadError(f"下载媒体失败：{type(exc).__name__}") from exc
        except OSError as exc:
            raise MediaDownloadError(f"写入临时媒体文件失败：{exc}") from exc
        finally:
            if temporary.exists():
                try:
                    temporary.unlink()
                except OSError:
                    pass

    async def download_media(
        self,
        media_url: str,
        destination: Path,
        *,
        max_bytes: int,
    ) -> DownloadResult:
        return await self._download(
            self.normalize_media_url(media_url),
            destination,
            max_bytes=max_bytes,
        )

    async def download_video_content(
        self,
        remote_id: str,
        destination: Path,
        *,
        max_bytes: int,
    ) -> DownloadResult:
        return await self._download(
            self._url(f"/v1/videos/{remote_id}/content"),
            destination,
            max_bytes=max_bytes,
        )
