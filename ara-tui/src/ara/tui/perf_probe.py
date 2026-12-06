"""Per-turn Textual rendering & refresh latency probes for `ara-tui`."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from textual.widgets import Markdown

if TYPE_CHECKING:
    from ara.tui.app import AraTuiApp


@dataclass(slots=True)
class TurnRenderPerf:
    """Per-turn Textual rendering and refresh latency measurements."""

    submitted: float
    queue_wait_ms: float
    run_id: str | None = None
    first_event: float | None = None
    last_event: float | None = None
    event_count: int = 0
    first_visible_text_ms: float | None = None
    first_text_widget: Markdown | None = None
    first_text_checked: bool = False
    markdown_update_count: int = 0
    markdown_update_total_ms: float = 0
    markdown_update_max_ms: float = 0
    action_batch_max_ms: float = 0
    refresh_wait_max_ms: float = 0
    refresh_stall_count: int = 0
    refresh_since: float | None = None
    pending_markdown: int = 0
    refresh_done: asyncio.Event = field(default_factory=asyncio.Event)
    cancel_requested: bool = False

    def record_event(self, event: object) -> None:
        now = time.monotonic()
        if self.first_event is None:
            self.first_event = now
        self.last_event = now
        self.event_count += 1
        if self.run_id is None:
            self.run_id = getattr(event, "run_id", None)

    def fields(self) -> dict[str, int | float]:
        stream_ms = (
            (self.last_event - self.first_event) * 1000
            if self.first_event is not None and self.last_event is not None
            else 0.0
        )
        values: dict[str, int | float] = {
            "queue_wait_ms": self.queue_wait_ms,
            "event_count": self.event_count,
            "stream_elapsed_ms": stream_ms,
            "markdown_update_count": self.markdown_update_count,
            "markdown_update_total_ms": self.markdown_update_total_ms,
            "markdown_update_max_ms": self.markdown_update_max_ms,
            "action_batch_max_ms": self.action_batch_max_ms,
            "refresh_wait_max_ms": self.refresh_wait_max_ms,
            "refresh_stall_count": self.refresh_stall_count,
        }
        if self.first_visible_text_ms is not None:
            values["first_visible_text_ms"] = self.first_visible_text_ms
        if self.event_count >= 2 and stream_ms > 0:
            values["events_per_s"] = self.event_count * 1000 / stream_ms
        return values


class TurnPerfProbe:
    """Tracks Textual refresh stalls and Markdown render latency for the active turn."""

    def __init__(self, app: AraTuiApp) -> None:
        self._app = app
        self.active: TurnRenderPerf | None = None

    def probe_refresh(self, perf: TurnRenderPerf) -> None:
        if self.active is not perf or self._app._unmounting or perf.refresh_since is not None:
            return
        perf.refresh_since = time.monotonic()
        perf.refresh_done.clear()
        if not self._app.call_after_refresh(self._app._record_turn_refresh, perf):
            perf.refresh_since = None

    def record_refresh(self, perf: TurnRenderPerf) -> None:
        if self.active is not perf or perf.refresh_since is None:
            return
        now = time.monotonic()
        wait_ms = (now - perf.refresh_since) * 1000
        perf.refresh_since = None
        perf.refresh_wait_max_ms = max(perf.refresh_wait_max_ms, wait_ms)
        perf.refresh_stall_count += wait_ms > 50
        if (widget := perf.first_text_widget) is not None:
            perf.first_text_widget = None
            perf.first_text_checked = True
            if widget.is_mounted and widget.is_on_screen and widget.screen is self._app.screen:
                perf.first_visible_text_ms = (now - perf.submitted) * 1000
        perf.refresh_done.set()

    async def wait_for_refresh(self, perf: TurnRenderPerf) -> None:
        try:
            async with asyncio.timeout(0.25):
                while perf.pending_markdown or perf.refresh_since is not None:
                    await perf.refresh_done.wait()
                    perf.refresh_done.clear()
        except TimeoutError:
            pass

    def markdown_update_start(self, perf: TurnRenderPerf) -> None:
        perf.pending_markdown += 1

    def markdown_update_complete(
        self,
        perf: TurnRenderPerf,
        widget: Markdown,
        elapsed_ms: float,
        nonempty: bool,
        completed: bool,
    ) -> None:
        perf.pending_markdown -= 1
        if self.active is not perf:
            return
        if completed:
            perf.markdown_update_count += 1
            perf.markdown_update_total_ms += elapsed_ms
            perf.markdown_update_max_ms = max(perf.markdown_update_max_ms, elapsed_ms)
            if nonempty and not perf.first_text_checked and perf.first_text_widget is None:
                perf.first_text_widget = widget
            self.probe_refresh(perf)
        if perf.refresh_since is None:
            perf.refresh_done.set()
