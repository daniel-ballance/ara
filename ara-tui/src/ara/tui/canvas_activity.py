"""Live Canvas call state and the TUI's viewport lease."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from ara.core.codrive.activity import CanvasActivityEvent

if TYPE_CHECKING:
    from ara.tui.canvas_controller import CanvasController


@dataclass
class CanvasCall:
    event: CanvasActivityEvent
    started: float

    @property
    def label(self) -> str:
        event = self.event
        preview = ", ".join(f"{key}={value!r}" for key, value in event.args_preview.items())
        seconds = event.duration_ms / 1000 if event.duration_ms is not None else time.monotonic() - self.started
        phase = "" if event.phase == "running" else f" · {event.phase}"
        return f"{'●' if event.phase == 'running' else '○'} {event.actor} {event.tool}({preview}) {seconds:.1f}s{phase}"


class CanvasActivity:
    def __init__(self) -> None:
        self.running: dict[tuple[str, str, str], CanvasCall] = {}
        self._finished: deque[tuple[str, str, str]] = deque(maxlen=256)
        self.latest: CanvasCall | None = None

    def apply(self, event: CanvasActivityEvent) -> bool:
        key = (event.thread_id, event.instance_id, event.call_id)
        if key in self._finished:
            return False
        call = self.running.get(key)
        if event.phase == "running":
            if call is not None:
                return False
            self.running[key] = CanvasCall(event, time.monotonic())
        else:
            self.running.pop(key, None)
            self._finished.append(key)
            self.latest = CanvasCall(event, call.started if call else time.monotonic())
        return True

    def prune(self, live_ids: set[str]) -> None:
        for key in tuple(self.running):
            if key[1] not in live_ids:
                del self.running[key]
                self._finished.append(key)

    @property
    def label(self) -> str:
        call = next(reversed(self.running.values()), self.latest)
        return call.label if call is not None else ""


@dataclass(frozen=True)
class CanvasViewport:
    thread_id: str
    page_id: str
    instance_id: str | None


class CanvasPresence:
    """Debounce page and focus reports and serialize heartbeats with explicit lease release."""

    def __init__(self, canvas: CanvasController) -> None:
        self._canvas = canvas
        self.client_id = uuid4().hex
        self.peers: dict[str, dict[str, Any]] = {}
        self._peer_generation = 0
        self._desired: CanvasViewport | None = None
        self._advertised: str | None = None
        self._changed = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._closing = False

    def set_viewport(self, viewport: CanvasViewport | None) -> None:
        if self._closing or viewport == self._desired:
            return
        self._desired = viewport
        self._changed.set()
        if self._task is None:
            self._task = asyncio.create_task(self._maintain(), name="ara-tui-canvas-presence")

    def update_peers(self, peers: Any) -> None:
        if isinstance(peers, list):
            self._peer_generation += 1
            self.peers = {
                peer["clientId"]: peer for peer in peers
                if isinstance(peer, dict) and isinstance(peer.get("clientId"), str)
                and peer["clientId"] != self.client_id
            }

    async def _maintain(self) -> None:
        while True:
            self._changed.clear()
            desired = self._desired
            if self._advertised is not None and (desired is None or self._advertised != desired.thread_id):
                thread, self._advertised = self._advertised, None
                await self._report(thread, None)
                continue
            if self._closing:
                return
            if desired is None:
                await self._changed.wait()
                continue
            await asyncio.sleep(0.12)
            if desired != self._desired:
                continue
            self._advertised = desired.thread_id
            await self._report(desired.thread_id, desired)
            try:
                await asyncio.wait_for(self._changed.wait(), timeout=15)
            except TimeoutError:
                pass

    async def _report(self, thread: str, viewport: CanvasViewport | None) -> None:
        app = self._canvas.app
        generation = self._peer_generation
        try:
            result = await asyncio.wait_for(app.transport.report_canvas_presence(
                active_page_id=viewport.page_id if viewport else None,
                focused_instance_id=viewport.instance_id if viewport else None,
                client_id=self.client_id, client_kind="tui", leaving=viewport is None, thread_id=thread,
            ), timeout=3)
        except Exception:
            return
        if (
            viewport is not None and self._desired == viewport and generation == self._peer_generation
            and isinstance(result, dict)
        ):
            self.update_peers(result.get("peers"))
            self._canvas.update_header()

    async def close(self) -> None:
        self._closing = True
        self._desired = None
        self._changed.set()
        if self._task is not None:
            await self._task
