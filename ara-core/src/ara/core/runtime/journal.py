"""Sequenced replay journal, per-thread status, and event / wakeup / reload listener fan-out."""

from __future__ import annotations

import asyncio
import inspect
from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from ag_ui.core import BaseEvent, CustomEvent

from ara.core.plugins import ReloadResult
from ara.core.protocol import THREAD_STATUS_EVENT_NAME, ThreadStatus
from ara.core.runtime.types import JournalRecord

if TYPE_CHECKING:
    from ara.core.session import AraRuntime


class EventJournal:
    """Monotonic AG-UI event journal (replay + multiplexed SSE), thread status, and listener fan-out."""

    def __init__(self, rt: AraRuntime) -> None:
        self._rt = rt
        # Monotonically sequenced event journal for replay & multiplexed SSE.
        self._records: deque[JournalRecord] = deque(maxlen=4000)
        self._next_seq: int = 0
        self._subscribers: set[tuple[str | None, asyncio.Queue[JournalRecord]]] = set()

    @property
    def last_seq(self) -> int:
        return self._next_seq

    def serialize_agui_event(self, event: BaseEvent) -> dict[str, Any]:
        return cast(dict[str, Any], event.model_dump(mode="json", by_alias=True, exclude_none=True))

    def record_journal_event(
        self,
        thread_id: str,
        event: BaseEvent,
        *,
        run_id: str | None = None,
    ) -> JournalRecord:
        rt = self._rt
        self._next_seq += 1
        payload = self.serialize_agui_event(event)
        payload.setdefault("threadId", thread_id)
        if run_id and "runId" not in payload:
            payload["runId"] = run_id
        payload["seq"] = self._next_seq
        rec = JournalRecord(
            seq=self._next_seq,
            thread_id=thread_id,
            run_id=run_id,
            event=payload,
        )
        self._records.append(rec)
        if thread_id in rt._thread_live_events:
            live = rt._thread_live_events[thread_id]
            live.append(payload)
            if len(live) > 1200:
                del live[:200]
        for filter_tid, sub_q in list(self._subscribers):
            if filter_tid is not None and filter_tid != thread_id:
                continue
            if sub_q.full():
                try:
                    sub_q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                sub_q.put_nowait(rec)
            except asyncio.QueueFull:
                pass
        return rec

    def set_thread_status(
        self,
        thread_id: str,
        status: ThreadStatus,
        *,
        run_id: str | None = None,
    ) -> None:
        rt = self._rt
        prev = rt._thread_status.get(thread_id)
        rt._thread_status[thread_id] = status
        if prev != status:
            self.record_journal_event(
                thread_id,
                CustomEvent(
                    name=THREAD_STATUS_EVENT_NAME,
                    value={"threadId": thread_id, "status": status, "runId": run_id},
                ),
                run_id=run_id,
            )

    def thread_status(self, thread_id: str) -> ThreadStatus:
        rt = self._rt
        if prompt := rt._thread_pending_ask.get(thread_id):
            return "needs_approval" if prompt.get("approval_tool") else "needs_answer"
        if rt._thread_pending_interrupts.get(thread_id):
            return "needs_approval"
        if rt._runs.is_thread_running(thread_id):
            return "running"
        stored = rt._thread_status.get(thread_id, "idle")
        return "idle" if stored in ("needs_answer", "needs_approval", "running") else stored

    def thread_run_started_at(self) -> dict[str, str]:
        """ISO start time of the run each active thread is executing."""
        rt = self._rt
        return {tid: at.isoformat() for tid, at in rt._thread_run_started_at.items()}

    def thread_statuses(self) -> dict[str, ThreadStatus]:
        rt = self._rt
        ids = (
            set(rt._thread_status.keys())
            | set(rt._active_queues.keys())
            | set(rt._thread_pending_interrupts.keys())
            | set(rt._thread_pending_ask.keys())
        )
        return {tid: rt.thread_status(tid) for tid in ids}

    def journal_since(
        self, *, after_seq: int = 0, thread_id: str | None = None
    ) -> tuple[list[JournalRecord], bool]:
        """Return `(records, has_gap)` for events with `seq > after_seq`.

        A cursor ahead of `last_seq` means the client saw a previous server
        process (sequence numbers restart at 1). That is reported as a gap and
        the whole current journal is replayed, because every record in it is
        new to that client.
        """
        has_gap = False
        if after_seq > self._next_seq:
            has_gap = True
            after_seq = 0
        elif after_seq > 0 and self._records and after_seq < self._records[0].seq - 1:
            has_gap = True
        records = [
            rec
            for rec in self._records
            if rec.seq > after_seq and (thread_id is None or rec.thread_id == thread_id)
        ]
        return records, has_gap

    def add_journal_subscriber(
        self, thread_id: str | None = None, *, maxsize: int = 512
    ) -> tuple[str | None, asyncio.Queue[JournalRecord]]:
        entry: tuple[str | None, asyncio.Queue[JournalRecord]] = (
            thread_id,
            asyncio.Queue(maxsize=maxsize),
        )
        self._subscribers.add(entry)
        return entry

    def remove_journal_subscriber(
        self, entry: tuple[str | None, asyncio.Queue[JournalRecord]]
    ) -> None:
        self._subscribers.discard(entry)

    def add_reload_listener(self, callback: Callable[[ReloadResult], Any]) -> None:
        """Register a listener invoked whenever `request_reload()` swaps generations."""
        rt = self._rt
        if callback not in rt._reload_listeners:
            rt._reload_listeners.append(callback)

    def remove_reload_listener(self, callback: Callable[[ReloadResult], Any]) -> None:
        rt = self._rt
        try:
            rt._reload_listeners.remove(callback)
        except ValueError:
            pass

    def add_event_listener(self, callback: Callable[[BaseEvent], Any]) -> None:
        """Subscribe to background AG-UI events published outside an active turn."""
        rt = self._rt
        if callback not in rt._event_listeners:
            rt._event_listeners.append(callback)

    def remove_event_listener(self, callback: Callable[[BaseEvent], Any]) -> None:
        """Unsubscribe a previously registered background event listener."""
        rt = self._rt
        try:
            rt._event_listeners.remove(callback)
        except ValueError:
            pass

    def add_wakeup_listener(self, callback: Callable[..., Any]) -> None:
        """Subscribe to prompt wakeups (e.g., from background MCP push events)."""
        rt = self._rt
        if callback not in rt._wakeup_listeners:
            rt._wakeup_listeners.append(callback)

    def remove_wakeup_listener(self, callback: Callable[..., Any]) -> None:
        """Unsubscribe a previously registered wakeup listener."""
        rt = self._rt
        try:
            rt._wakeup_listeners.remove(callback)
        except ValueError:
            pass

    def broadcast_event(self, event: BaseEvent) -> None:
        """Broadcast a project-wide event to BOTH `_journal` (global) and all `_event_listeners`.

        Unlike `publish_event()`, global broadcasts are never swallowed by an
        active command sink or single turn queue.
        """
        rt = self._rt
        self.record_journal_event("", event)
        for cb in list(rt._event_listeners):
            try:
                res = cb(event)
                if inspect.isawaitable(res):
                    rt._spawn_bg_task(res)
            except Exception:
                pass

    def publish_event(self, event: BaseEvent, *, thread_id: str | None = None) -> None:
        """Emit an AG-UI event into the matching active turn queue or to background listeners."""
        rt = self._rt
        active_q: asyncio.Queue[BaseEvent | None] | None = None
        if thread_id is not None:
            active_q = rt._active_queues.get(thread_id)
        elif len(rt._active_queues) == 1:
            active_q = next(iter(rt._active_queues.values()))
        if active_q is not None:
            active_q.put_nowait(event)
            return
        for cb in list(rt._event_listeners):
            try:
                res = cb(event)
                if inspect.isawaitable(res):
                    rt._spawn_bg_task(res)
            except Exception:
                pass

    def trigger_wakeup(self, prompt: str, *, thread_id: str | None = None) -> bool:
        """Deliver a background wakeup prompt scoped to `thread_id` (or active thread).

        Returns True when at least one listener accepted the wakeup (listeners may
        return `False` explicitly to indicate the thread did not match their filter).
        """
        from ara.telemetry import _THREAD_ID_VAR

        rt = self._rt
        target_thread = thread_id or _THREAD_ID_VAR.get() or rt._thread_id
        delivered = False
        for cb in list(rt._wakeup_listeners):
            try:
                params = inspect.signature(cb).parameters
                accepts_two = len(params) >= 2 or any(
                    p.kind == inspect.Parameter.VAR_POSITIONAL for p in params.values()
                )
                res = cb(prompt, target_thread) if accepts_two else cb(prompt)
                if res is False:
                    continue
                delivered = True
                if inspect.isawaitable(res):
                    rt._spawn_bg_task(res)
            except Exception:
                pass
        return delivered
