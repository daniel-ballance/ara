"""AG-UI to Slack streaming relay (`chat.*Stream` with automatic `postMessage`/`update` fallback)."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from typing import Any

from ara.core.bots.models import BotProfile
from ara.core.slack.client import SlackApiError, SlackWebClient

logger = logging.getLogger("ara.core.slack.relay")


class SlackTurnBackend:
    """Protocol/adapter decoupling `SlackBotBridge` from direct HTTP vs in-process Hub calls."""

    async def stream_turn(
        self,
        bot: BotProfile,
        *,
        thread_id: str,
        prompt: str,
        resume: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        raise NotImplementedError
        yield {}  # pragma: no cover

    async def reply_ask_user(
        self, bot: BotProfile, *, thread_id: str, request_id: str, answers: dict[str, Any]
    ) -> None:
        raise NotImplementedError

    async def get_surfaces(
        self, bot: BotProfile, *, thread_id: str | None = None, board_id: str | None = None
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def dispatch_surface_action(
        self,
        bot: BotProfile,
        *,
        scope_id: str,
        surface_id: str,
        component_id: str,
        action_name: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def list_routines(self, bot: BotProfile) -> list[dict[str, Any]]:
        return []


class SlackStreamRelay:
    """Streams AG-UI text & tool steps via `chat.*Stream`, falling back to `postMessage`/`update`."""

    def __init__(self, web: SlackWebClient, *, channel: str, thread_ts: str | None) -> None:
        self._web = web
        self._channel = channel
        self._thread_ts = thread_ts
        self._stream_ts: str | None = None
        self._fallback_ts: str | None = None
        self._use_fallback = not bool(thread_ts)
        self._text_buf: list[str] = []
        self._full_text: list[str] = []
        self._pending_chunks: list[dict[str, Any]] = []
        self._last_flush = 0.0

    @property
    def full_text(self) -> str:
        return "".join(self._full_text).strip()

    async def append_text(self, delta: str) -> None:
        if not delta:
            return
        self._text_buf.append(delta)
        self._full_text.append(delta)
        if time.monotonic() - self._last_flush >= 0.35:
            await self.flush()

    async def append_task(self, *, task_id: str, title: str, status: str) -> None:
        self._pending_chunks.append(
            {"type": "task_update", "id": task_id, "title": title[:120], "status": status}
        )
        await self.flush()

    async def flush(self) -> None:
        text_delta = "".join(self._text_buf)
        self._text_buf.clear()
        chunks = list(self._pending_chunks)
        self._pending_chunks.clear()
        if not text_delta and not chunks:
            return
        self._last_flush = time.monotonic()

        if not self._use_fallback:
            try:
                if self._stream_ts is None:
                    resp = await self._web.chat_start_stream(
                        channel=self._channel,
                        thread_ts=self._thread_ts,
                        markdown_text=text_delta,
                        chunks=chunks or None,
                    )
                    self._stream_ts = str(resp.get("ts") or "")
                else:
                    await self._web.chat_append_stream(
                        channel=self._channel,
                        ts=self._stream_ts,
                        markdown_text=text_delta,
                        chunks=chunks or None,
                    )
                return
            except SlackApiError as exc:
                logger.info("Slack native streaming unavailable (%s); falling back to post/update.", exc.error)
                self._use_fallback = True

        rendered = self.full_text or "Working…"
        if self._fallback_ts is None:
            resp = await self._web.chat_post_message(
                channel=self._channel, thread_ts=self._thread_ts, text=rendered[:3900]
            )
            self._fallback_ts = str(resp.get("ts") or "")
        else:
            await self._web.chat_update(
                channel=self._channel, ts=self._fallback_ts, text=rendered[:3900]
            )

    async def finish(self, *, blocks: list[dict[str, Any]] | None = None) -> None:
        await self.flush()
        if self._stream_ts and not self._use_fallback:
            try:
                await self._web.chat_stop_stream(
                    channel=self._channel, ts=self._stream_ts, blocks=blocks
                )
                return
            except SlackApiError:
                pass
        if self._fallback_ts:
            await self._web.chat_update(
                channel=self._channel,
                ts=self._fallback_ts,
                text=(self.full_text or "Done.")[:3900],
                blocks=blocks,
            )
        elif self.full_text or blocks:
            await self._web.chat_post_message(
                channel=self._channel,
                thread_ts=self._thread_ts,
                text=(self.full_text or "Updated.")[:3900],
                blocks=blocks,
            )
