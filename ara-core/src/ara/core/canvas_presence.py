"""Ephemeral per-thread Canvas viewport presence, path-level draft patching, and user-activity ring.

100% UI-framework-free (only stdlib + Pydantic). Keeps live "what is the user
looking at and editing right now" state out of durable JSONL session files so
prompt prefixes stay cached and concurrent human/agent edits never clobber
sibling `dataModel` paths.
"""

from __future__ import annotations

import copy
from collections import OrderedDict, deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic_core import to_json, to_jsonable_python

from ara.core.canvas_bindings import (
    set_json_pointer,
    validate_json_pointer,
)

MAX_TRACKED_THREADS = 128
MAX_USER_EVENTS_PER_THREAD = 12
MAX_PATCH_KEYS = 64
MAX_PATCH_PAYLOAD_BYTES = 32 * 1024


class ViewportPresence(BaseModel):
    """Latest reported client Canvas viewport state for a thread."""

    model_config = ConfigDict(populate_by_name=True)

    active_page_id: str | None = Field(default=None, alias="activePageId")
    focused_instance_id: str | None = Field(default=None, alias="focusedInstanceId")
    focused_surface_id: str | None = Field(default=None, alias="focusedSurfaceId")
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True, slots=True)
class UserCanvasEvent:
    """One compact user-driven Canvas event for the agent's next turn manifest."""

    kind: str
    summary: str
    at: datetime = field(default_factory=lambda: datetime.now(UTC))


def apply_data_model_patch(
    data_model: Mapping[str, Any],
    patch: Mapping[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Apply a JSON-pointer leaf patch `{ "/path": value }` onto `data_model`.

    Returns `(next_data_model, changed_paths)` without touching sibling keys so
    concurrent agent updates to unrelated paths are never clobbered.
    """
    if not isinstance(patch, Mapping) or not patch:
        raise ValueError("`patch` must be a non-empty object of JSON pointer -> value.")
    if len(patch) > MAX_PATCH_KEYS:
        raise ValueError(f"`patch` exceeds maximum of {MAX_PATCH_KEYS} paths.")
    if len(to_json(to_jsonable_python(dict(patch)))) > MAX_PATCH_PAYLOAD_BYTES:
        raise ValueError(f"`patch` exceeds maximum payload size ({MAX_PATCH_PAYLOAD_BYTES} bytes).")

    next_model: dict[str, Any] = copy.deepcopy(dict(data_model))
    changed: list[str] = []
    for raw_path, raw_val in patch.items():
        ptr = validate_json_pointer(str(raw_path), allow_root=False)
        next_model = set_json_pointer(next_model, ptr, to_jsonable_python(raw_val))
        changed.append(ptr)
    return next_model, changed


def _compact_val(value: Any, limit: int = 48) -> str:
    if isinstance(value, str):
        cleaned = value.replace("\r", " ").replace("\n", " ")
        return repr(cleaned if len(cleaned) <= limit else cleaned[: limit - 3] + "...")
    text = str(value).replace("\r", " ").replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 3] + "..."


def format_patch_summary(surface_id: str, patch: Mapping[str, Any]) -> str:
    """Render a terse 1-line summary of user draft edits for the agent manifest."""
    pairs = [f"{k}={_compact_val(v)}" for k, v in list(patch.items())[:4]]
    extra = f" (+{len(patch) - 4} more)" if len(patch) > 4 else ""
    return f"user edited {surface_id!r}: {', '.join(pairs)}{extra}"


class CanvasPresenceStore:
    """Bounded in-memory per-thread store of user Canvas focus & recent solo actions."""

    def __init__(
        self,
        *,
        max_threads: int = MAX_TRACKED_THREADS,
        max_events: int = MAX_USER_EVENTS_PER_THREAD,
    ) -> None:
        self._max_threads = max_threads
        self._max_events = max_events
        self._presence: OrderedDict[str, ViewportPresence] = OrderedDict()
        self._events: OrderedDict[str, deque[UserCanvasEvent]] = OrderedDict()

    def _touch(self, store: OrderedDict[str, Any], thread_id: str) -> None:
        if thread_id in store:
            store.move_to_end(thread_id)
        while len(store) > self._max_threads:
            store.popitem(last=False)

    def update_presence(
        self,
        thread_id: str,
        *,
        active_page_id: str | None = None,
        focused_instance_id: str | None = None,
        focused_surface_id: str | None = None,
    ) -> ViewportPresence:
        prev = self._presence.get(thread_id)
        cleaned_page = active_page_id.strip()[:48] if isinstance(active_page_id, str) and active_page_id.strip() else None
        cleaned_iid = focused_instance_id.strip()[:80] if isinstance(focused_instance_id, str) and focused_instance_id.strip() else None
        cleaned_sid = focused_surface_id.strip()[:161] if isinstance(focused_surface_id, str) and focused_surface_id.strip() else None
        next_presence = ViewportPresence(
            active_page_id=cleaned_page,
            focused_instance_id=cleaned_iid,
            focused_surface_id=cleaned_sid,
        )
        self._presence[thread_id] = next_presence
        self._touch(self._presence, thread_id)
        if prev is not None and cleaned_page and prev.active_page_id != cleaned_page:
            self.record_event(thread_id, "page", f"user switched to page {cleaned_page!r}")
        return next_presence

    def get_presence(self, thread_id: str) -> ViewportPresence | None:
        return self._presence.get(thread_id)

    def record_event(self, thread_id: str, kind: str, summary: str) -> None:
        cleaned = " ".join(str(summary).split()).strip()[:200]
        if not cleaned:
            return
        buf = self._events.get(thread_id)
        if buf is None:
            buf = deque(maxlen=self._max_events)
            self._events[thread_id] = buf
        self._touch(self._events, thread_id)
        # Coalesce consecutive draft edits to the same prefix so typing doesn't spam the ring.
        if kind == "draft" and buf and buf[-1].kind == "draft":
            prev_prefix = buf[-1].summary.split(":", 1)[0]
            cur_prefix = cleaned.split(":", 1)[0]
            if prev_prefix == cur_prefix:
                buf[-1] = UserCanvasEvent(kind=kind, summary=cleaned)
                return
        buf.append(UserCanvasEvent(kind=kind, summary=cleaned))

    def list_events(self, thread_id: str) -> list[UserCanvasEvent]:
        buf = self._events.get(thread_id)
        return list(buf) if buf else []

    def clear_thread(self, thread_id: str) -> None:
        self._presence.pop(thread_id, None)
        self._events.pop(thread_id, None)

    def format_presence_manifest(self, thread_id: str) -> str:
        """Render a compact, prompt-cache-friendly manifest block of user presence & recent solo activity."""
        presence = self._presence.get(thread_id)
        events = self.list_events(thread_id)
        if presence is None and not events:
            return ""
        lines: list[str] = []
        if presence is not None and (presence.active_page_id or presence.focused_surface_id or presence.focused_instance_id):
            bits: list[str] = []
            if presence.active_page_id:
                bits.append(f"active_page={presence.active_page_id!r}")
            focus = presence.focused_surface_id or presence.focused_instance_id
            if focus:
                bits.append(f"focused={focus!r}")
            lines.append(f"[User Canvas view: {', '.join(bits)}]")
        if events:
            lines.append("[Recent user Canvas activity (chronological)]")
            for ev in events[-8:]:
                lines.append(f"- {ev.summary}")
        return "\n".join(lines)
