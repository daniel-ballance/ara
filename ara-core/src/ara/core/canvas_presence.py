"""Ephemeral viewport leases and recent Canvas activity for each thread."""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ara.core.canvas.data_patch import apply_data_model_patch as apply_data_model_patch

MAX_TRACKED_THREADS = 128
MAX_CLIENTS_PER_THREAD = 16
MAX_USER_EVENTS_PER_THREAD = 12

ClientKind = Literal["web", "app", "tui", "other"]


class ViewportPresence(BaseModel):
    """Latest visible state of one client's Canvas viewport."""

    model_config = ConfigDict(populate_by_name=True, frozen=True)

    client_id: str = Field(alias="clientId")
    client_kind: ClientKind = Field(alias="clientKind")
    active_page_id: str | None = Field(default=None, alias="activePageId")
    focused_instance_id: str | None = Field(default=None, alias="focusedInstanceId")
    focused_surface_id: str | None = Field(default=None, alias="focusedSurfaceId")
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC), alias="updatedAt")

    def visible(self) -> tuple[Any, ...]:
        return self.client_kind, self.active_page_id, self.focused_instance_id, self.focused_surface_id

    def to_wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


@dataclass(frozen=True, slots=True)
class UserCanvasEvent:
    kind: str
    summary: str
    updated_at: float


@dataclass(frozen=True, slots=True)
class _Lease:
    peer: ViewportPresence
    updated_at: float


@dataclass(slots=True)
class _ThreadPresence:
    clients: OrderedDict[str, _Lease]
    events: deque[UserCanvasEvent]

    def peers(self) -> list[ViewportPresence]:
        return [lease.peer for _, lease in sorted(self.clients.items())]


def _compact_val(value: Any, limit: int = 48) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ")
    compact = text if len(text) <= limit else text[: limit - 3] + "..."
    return repr(compact) if isinstance(value, str) else compact


def format_patch_summary(surface_id: str, patch: Mapping[str, Any], deletes: Sequence[str] = ()) -> str:
    changes = [f"{path}={_compact_val(value)}" for path, value in patch.items()]
    changes.extend(f"deleted {path}" for path in deletes)
    extra = f" (+{len(changes) - 4} more)" if len(changes) > 4 else ""
    return f"user edited {surface_id!r}: {', '.join(changes[:4])}{extra}"


class CanvasPresenceStore:
    """A bounded LRU of threads with expiring leases and recent activity."""

    def __init__(
        self, *, max_threads: int = MAX_TRACKED_THREADS, max_events: int = MAX_USER_EVENTS_PER_THREAD,
        max_clients: int = MAX_CLIENTS_PER_THREAD, ttl: float = 45, event_ttl: float = 1800.0,
        clock: Callable[[], float] = time.monotonic,
        on_change: Callable[[str, list[ViewportPresence]], None] | None = None,
    ) -> None:
        if min(max_threads, max_events, max_clients, ttl, event_ttl) <= 0:
            raise ValueError("Presence budgets and TTL must be positive.")
        self._max_threads = max_threads
        self._max_events = max_events
        self._max_clients = max_clients
        self._clock = clock
        self._ttl = ttl
        self._event_ttl = event_ttl
        self._on_change = on_change
        self._threads: OrderedDict[str, _ThreadPresence] = OrderedDict()

    def _emit(self, thread_id: str, peers: list[ViewportPresence]) -> None:
        if self._on_change is not None:
            self._on_change(thread_id, peers)

    def _expire(self, now: float, *, except_thread: str | None = None) -> None:
        for thread_id, entry in list(self._threads.items()):
            count = len(entry.clients)
            while entry.clients and next(iter(entry.clients.values())).updated_at + self._ttl <= now:
                entry.clients.popitem(last=False)
            while entry.events and entry.events[0].updated_at + self._event_ttl <= now:
                entry.events.popleft()
            if not entry.clients and not entry.events and thread_id != except_thread:
                self._threads.pop(thread_id, None)
            if len(entry.clients) != count and thread_id != except_thread:
                self._emit(thread_id, entry.peers())

    def _touch(self, thread_id: str) -> _ThreadPresence:
        entry = self._threads.get(thread_id)
        if entry is None:
            entry = _ThreadPresence(OrderedDict(), deque(maxlen=self._max_events))
            self._threads[thread_id] = entry
        self._threads.move_to_end(thread_id)
        while len(self._threads) > self._max_threads:
            evicted, previous = self._threads.popitem(last=False)
            if previous.clients:
                self._emit(evicted, [])
        return entry

    def update_presence(
        self, thread_id: str, *, client_id: str | None = None, client_kind: ClientKind = "web",
        active_page_id: str | None = None, focused_instance_id: str | None = None,
        focused_surface_id: str | None = None, leaving: bool = False,
    ) -> ViewportPresence | None:
        client = "legacy" if client_id is None else client_id.strip()
        if not client or len(client) > 80:
            raise ValueError("Canvas presence client ID must have 1–80 characters.")
        entry = self._threads.get(thread_id)
        before = {key: item.peer.visible() for key, item in entry.clients.items()} if entry else {}
        now = self._clock()
        self._expire(now, except_thread=thread_id)
        entry = self._threads.get(thread_id)
        peer = None
        if leaving:
            if entry is not None:
                entry.clients.pop(client, None)
        else:
            entry = self._touch(thread_id)
            previous = entry.clients.pop(client, None)
            peer = ViewportPresence(
                client_id=client, client_kind=client_kind, active_page_id=active_page_id,
                focused_instance_id=focused_instance_id, focused_surface_id=focused_surface_id,
            )
            entry.clients[client] = _Lease(peer, now)
            if len(entry.clients) > self._max_clients:
                entry.clients.popitem(last=False)
            if previous and active_page_id and previous.peer.active_page_id != active_page_id:
                self._append_event(entry, now, "page", f"user switched to page {active_page_id!r}")
        if entry is not None:
            after = {key: item.peer.visible() for key, item in entry.clients.items()}
            if not after and not entry.events:
                self._threads.pop(thread_id, None)
            if before != after:
                self._emit(thread_id, entry.peers())
        return peer

    def get_presence(self, thread_id: str) -> ViewportPresence | None:
        """Return the latest active peer for legacy manifest callers."""
        self._expire(self._clock())
        entry = self._threads.get(thread_id)
        return next(reversed(entry.clients.values())).peer if entry and entry.clients else None

    def peers(self, thread_id: str) -> list[ViewportPresence]:
        self._expire(self._clock())
        entry = self._threads.get(thread_id)
        return entry.peers() if entry else []

    def reconcile(self, thread_id: str, *, page_ids: set[str], focused_pages: dict[str, str]) -> None:
        """Clear leases' references to removed pages and moved or removed tiles."""
        self._expire(self._clock())
        entry = self._threads.get(thread_id)
        if entry is None:
            return
        changed = False
        for client, lease in list(entry.clients.items()):
            peer = lease.peer
            changes: dict[str, Any] = {}
            if peer.active_page_id and peer.active_page_id not in page_ids:
                changes["active_page_id"] = None
            if peer.focused_instance_id:
                page = focused_pages.get(peer.focused_instance_id)
                if page is None or (peer.active_page_id is not None and peer.active_page_id != page):
                    changes.update(focused_instance_id=None, focused_surface_id=None)
            if changes:
                entry.clients[client] = _Lease(peer.model_copy(update=changes), lease.updated_at)
                changed = True
        if changed:
            self._emit(thread_id, entry.peers())

    def clear(self, thread_id: str | None = None) -> None:
        if thread_id is None:
            self._threads.clear()
        else:
            entry = self._threads.pop(thread_id, None)
            if entry is not None and entry.clients:
                self._emit(thread_id, [])

    def record_event(self, thread_id: str, kind: str, summary: str) -> None:
        cleaned = " ".join(str(summary).split())[:200]
        if cleaned:
            now = self._clock()
            self._expire(now)
            self._append_event(self._touch(thread_id), now, kind, cleaned)

    @staticmethod
    def _append_event(entry: _ThreadPresence, now: float, kind: str, summary: str) -> None:
        event = UserCanvasEvent(kind, summary, now)
        events = entry.events
        if (
            kind == "draft" and events and events[-1].kind == "draft"
            and events[-1].summary.split(":", 1)[0] == summary.split(":", 1)[0]
        ):
            events[-1] = event
            return
        events.append(event)

    def list_events(self, thread_id: str) -> list[UserCanvasEvent]:
        self._expire(self._clock())
        entry = self._threads.get(thread_id)
        return list(entry.events) if entry else []

    def is_page_visible(self, thread_id: str, page_id: str) -> bool:
        """Return True if at least one active client viewport lease currently views `page_id`."""
        return any(
            peer.active_page_id in (page_id, None)
            for peer in self.peers(thread_id)
        )

    def format_presence_manifest(self, thread_id: str) -> str:
        lines = []
        for peer in self.peers(thread_id):
            fields = []
            if peer.active_page_id:
                fields.append(f"active_page={peer.active_page_id!r}")
            if focus := peer.focused_surface_id or peer.focused_instance_id:
                fields.append(f"focused={focus!r}")
            if fields:
                lines.append(f"[User Canvas view: {', '.join(fields)}]")
        if events := self.list_events(thread_id):
            lines.append("[Recent user Canvas activity (chronological)]")
            lines.extend(f"- {event.summary}" for event in events[-8:])
        return "\n".join(lines)
