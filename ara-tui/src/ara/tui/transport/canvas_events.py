"""Passive Canvas journal delivery for in-process and remote TUI clients."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlencode, urljoin

from ag_ui.core import BaseEvent, CustomEvent
from pydantic_core import from_json

from ara.core.protocol import (
    CANVAS_ACTIVITY_EVENT_NAME,
    CANVAS_COMMIT_EVENT_NAME,
    CANVAS_PRESENCE_EVENT_NAME,
    JOURNAL_GAP_EVENT_NAME,
)
from ara.core.session import AraRuntime
from ara.tui.transport.protocol import UnsubscribeFn
from ara.tui.transport.sse import iter_sse_payloads

logger = logging.getLogger(__name__)

CANVAS_EVENTS = frozenset({CANVAS_ACTIVITY_EVENT_NAME, CANVAS_COMMIT_EVENT_NAME, CANVAS_PRESENCE_EVENT_NAME})


def is_canvas_event(event: BaseEvent) -> bool:
    return isinstance(event, CustomEvent) and event.name in CANVAS_EVENTS


def subscribe_local_canvas(
    runtime: AraRuntime, on_event: Callable[[BaseEvent], Any],
) -> UnsubscribeFn:
    """Journal subscriptions see Canvas events even while a turn owns the live queue."""
    entry = runtime.add_journal_subscriber(runtime.thread_id)
    _, queue = entry

    async def listen() -> None:
        while True:
            record = await queue.get()
            if record.event.get("name") in CANVAS_EVENTS:
                on_event(CustomEvent.model_validate(record.event))

    task = asyncio.create_task(listen(), name="ara-tui-local-canvas-events")

    async def unsubscribe() -> None:
        runtime.remove_journal_subscriber(entry)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    return unsubscribe


class RemoteCanvasJournal:
    """Track the server cursor across SSE reconnects without replaying old viewport state."""

    def __init__(self) -> None:
        self.available = False
        self._runtime_id: str | None = None
        self._seq = 0
        self._gap_floor = 0

    def initialize(self, health: dict[str, Any]) -> None:
        seq, runtime_id = health.get("lastSeq"), health.get("runtimeId")
        if not self.available and isinstance(seq, int) and isinstance(runtime_id, str):
            self.available = True
            self._seq = seq
            self._gap_floor = seq
            self._runtime_id = runtime_id

    def _receive(self, data: dict[str, Any], on_event: Callable[[BaseEvent], Any]) -> None:
        name = data.get("name")
        if name == JOURNAL_GAP_EVENT_NAME:
            value = data.get("value") or {}
            restarted = bool(value.get("restarted"))
            requested_after = value.get("requestedAfter")
            last_seq = value.get("lastSeq")
            self._runtime_id = value.get("runtimeId")
            # Keep `_seq` below the retained replay records the server emits right after the gap,
            # while tracking `lastSeq` as a reconnect floor if no retained records follow.
            self._seq = 0 if restarted else (requested_after if isinstance(requested_after, int) else self._seq)
            self._gap_floor = last_seq if isinstance(last_seq, int) else self._seq
            on_event(CustomEvent.model_validate(data))
            return
        seq = data.get("seq")
        if not isinstance(seq, int) or seq <= self._seq:
            return
        self._seq = seq
        if seq > self._gap_floor:
            self._gap_floor = seq
        if name in CANVAS_EVENTS:
            on_event(CustomEvent.model_validate(data))

    async def listen(
        self, client: Any, base_url: str, headers: dict[str, str], thread_id: str,
        on_event: Callable[[BaseEvent], Any],
    ) -> None:
        backoff = 0.5
        while self.available:
            query = urlencode({"after": max(self._seq, self._gap_floor), "runtimeId": self._runtime_id})
            url = urljoin(base_url, f"threads/{quote(thread_id, safe='')}/events?{query}")
            try:
                async with client.stream("GET", url, headers={"Accept": "text/event-stream", **headers}) as response:
                    if response.status_code in (401, 403, 404, 405, 501):
                        self.available = False
                        return
                    response.raise_for_status()
                    async for payload in iter_sse_payloads(response):
                        data = from_json(payload)
                        if isinstance(data, dict):
                            self._receive(data, on_event)
                            backoff = 0.5
            except Exception as exc:
                logger.debug("Canvas journal interrupted (%s)", type(exc).__name__)
            self._seq = max(self._seq, self._gap_floor)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 5)
