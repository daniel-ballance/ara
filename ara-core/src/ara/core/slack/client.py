"""Async Slack Web API (`httpx2`) and Socket Mode (`websockets`) client with zero extra dependencies."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import websockets

from ara.providers._http import create_async_http_client

logger = logging.getLogger("ara.core.slack.client")

SLACK_API_BASE = "https://slack.com/api"


class SlackApiError(RuntimeError):
    """Raised when Slack Web API returns `ok: false`."""

    def __init__(self, method: str, error: str, payload: dict[str, Any] | None = None) -> None:
        super().__init__(f"Slack API {method} failed: {error}")
        self.method = method
        self.error = error
        self.payload = payload or {}


@dataclass
class SocketStatus:
    state: str = "disconnected"
    bot_user_id: str | None = None
    team_name: str | None = None
    last_error: str | None = None
    connected_at: float | None = None

    def to_wire(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "botUserId": self.bot_user_id,
            "teamName": self.team_name,
            "lastError": self.last_error,
            "connectedAt": self.connected_at,
        }


class SlackWebClient:
    """Minimal async Slack Web API client built on `httpx2`."""

    def __init__(self, bot_token: str, *, base_url: str = SLACK_API_BASE) -> None:
        self._bot_token = bot_token
        self._base_url = base_url.rstrip("/")

    async def api_call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        *,
        token: str | None = None,
    ) -> dict[str, Any]:
        auth = token or self._bot_token
        headers = {"Authorization": f"Bearer {auth}", "Content-Type": "application/json; charset=utf-8"}
        async with create_async_http_client(timeout=20.0) as client:
            resp = await client.post(
                f"{self._base_url}/{method}",
                headers=headers,
                json=payload or {},
            )
            resp.raise_for_status()
            data = resp.json()
        if not isinstance(data, dict) or not data.get("ok"):
            err = str(data.get("error") if isinstance(data, dict) else "invalid_response")
            raise SlackApiError(method, err, data if isinstance(data, dict) else None)
        return data

    async def auth_test(self) -> dict[str, Any]:
        return await self.api_call("auth.test")

    async def apps_connections_open(self, app_token: str) -> str:
        data = await self.api_call("apps.connections.open", {}, token=app_token)
        url = str(data.get("url") or "")
        if not url:
            raise SlackApiError("apps.connections.open", "missing_socket_url", data)
        return url

    async def chat_post_message(
        self,
        *,
        channel: str,
        text: str,
        thread_ts: str | None = None,
        blocks: list[dict[str, Any]] | None = None,
        username: str | None = None,
        icon_emoji: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"channel": channel, "text": text}
        if thread_ts:
            body["thread_ts"] = thread_ts
        if blocks:
            body["blocks"] = blocks
        if username:
            body["username"] = username
        if icon_emoji:
            body["icon_emoji"] = icon_emoji
        return await self.api_call("chat.postMessage", body)

    async def chat_update(
        self,
        *,
        channel: str,
        ts: str,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"channel": channel, "ts": ts, "text": text}
        if blocks is not None:
            body["blocks"] = blocks
        return await self.api_call("chat.update", body)

    async def chat_start_stream(
        self,
        *,
        channel: str,
        thread_ts: str | None = None,
        markdown_text: str = "",
        chunks: list[dict[str, Any]] | None = None,
        task_display_mode: str = "timeline",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "channel": channel,
            "task_display_mode": task_display_mode,
        }
        if thread_ts:
            body["thread_ts"] = thread_ts
        if markdown_text:
            body["markdown_text"] = markdown_text
        if chunks:
            body["chunks"] = chunks
        return await self.api_call("chat.startStream", body)

    async def download_private_file(self, url: str, *, max_bytes: int = 10 * 1024 * 1024) -> bytes:
        """Download a Slack private file attachment (restricted to `https://*.slack.com/`)."""
        from urllib.parse import urlsplit

        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or not (host == "files.slack.com" or host.endswith(".slack.com")):
            raise ValueError(f"Refusing non-Slack private file URL: {url!r}")
        async with create_async_http_client(timeout=30.0) as client:
            resp = await client.get(url, headers={"Authorization": f"Bearer {self._bot_token}"})
            resp.raise_for_status()
            if len(resp.content) > max_bytes:
                raise ValueError(f"Slack attachment exceeds {max_bytes} byte limit.")
            return resp.content

    async def chat_append_stream(
        self,
        *,
        channel: str,
        ts: str,
        markdown_text: str = "",
        chunks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"channel": channel, "ts": ts}
        if markdown_text:
            body["markdown_text"] = markdown_text
        if chunks:
            body["chunks"] = chunks
        return await self.api_call("chat.appendStream", body)

    async def chat_stop_stream(
        self,
        *,
        channel: str,
        ts: str,
        markdown_text: str = "",
        blocks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"channel": channel, "ts": ts}
        if markdown_text:
            body["markdown_text"] = markdown_text
        if blocks:
            body["blocks"] = blocks
        return await self.api_call("chat.stopStream", body)

    async def views_publish(self, *, user_id: str, view: dict[str, Any]) -> dict[str, Any]:
        return await self.api_call("views.publish", {"user_id": user_id, "view": view})

    async def reactions_add(self, *, channel: str, timestamp: str, name: str) -> None:
        try:
            await self.api_call("reactions.add", {"channel": channel, "timestamp": timestamp, "name": name})
        except SlackApiError:
            pass


EnvelopeHandler = Callable[[dict[str, Any]], Awaitable[None]]


class SlackSocketClient:
    """Persistent outbound Slack Socket Mode receiver with immediate ACK and backoff reconnect."""

    def __init__(
        self,
        *,
        web: SlackWebClient,
        app_token: str,
        on_envelope: EnvelopeHandler,
    ) -> None:
        self._web = web
        self._app_token = app_token
        self._on_envelope = on_envelope
        self.status = SocketStatus()
        self._task: asyncio.Task[None] | None = None
        self._handlers: set[asyncio.Task[None]] = set()
        self._stop_event = asyncio.Event()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop(), name="ara-slack-socket")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._handlers:
            for t in list(self._handlers):
                t.cancel()
            await asyncio.gather(*self._handlers, return_exceptions=True)
            self._handlers.clear()
        self.status.state = "disconnected"

    async def _run_loop(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                self.status.state = "connecting"
                auth = await self._web.auth_test()
                self.status.bot_user_id = str(auth.get("user_id") or "") or None
                self.status.team_name = str(auth.get("team") or "") or None
                ws_url = await self._web.apps_connections_open(self._app_token)
                async with websockets.connect(ws_url, ping_interval=20, ping_timeout=20) as ws:
                    self.status.state = "connected"
                    self.status.last_error = None
                    self.status.connected_at = time.time()
                    backoff = 1.0
                    async for raw in ws:
                        if self._stop_event.is_set():
                            break
                        envelope = json.loads(raw) if isinstance(raw, (str, bytes)) else {}
                        env_id = envelope.get("envelope_id")
                        if env_id:
                            await ws.send(json.dumps({"envelope_id": env_id}))
                        if envelope.get("type") == "disconnect":
                            break
                        self._dispatch(envelope)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.status.state = "error"
                self.status.last_error = str(exc)
                logger.warning("Slack Socket Mode connection error (retrying in %.1fs): %s", backoff, exc)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)

    def _dispatch(self, envelope: dict[str, Any]) -> None:
        task = asyncio.create_task(self._safe_handle(envelope), name="ara-slack-envelope")
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)

    async def _safe_handle(self, envelope: dict[str, Any]) -> None:
        try:
            await self._on_envelope(envelope)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Slack envelope handler failed")
