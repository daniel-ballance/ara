"""Pure AG-UI 1.0 event reducer driving Ara's Textual TUI.

This module intentionally avoids any Textual imports so every protocol edge
case (streaming chunks, reasoning, tool calls, interrupts, MCP Apps, A2UI
snapshots/patches, subagents, errors, and cancellation) is deterministically
unit-tested in isolation.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any
from uuid import uuid4

from ag_ui.core import (
    ActivityDeltaEvent,
    ActivitySnapshotEvent,
    AssistantMessage,
    BaseEvent,
    CustomEvent,
    MessagesSnapshotEvent,
    ReasoningEndEvent,
    ReasoningMessageChunkEvent,
    ReasoningMessageContentEvent,
    ReasoningMessageEndEvent,
    ReasoningMessageStartEvent,
    ReasoningStartEvent,
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    RunStartedEvent,
    SubagentErrorEvent,
    SubagentFinishedEvent,
    SubagentStartedEvent,
    TextMessageChunkEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallChunkEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
    ToolMessage,
    UserMessage,
)

from ara.core import (
    ASK_USER_EVENT_NAME,
    ASK_USER_RESOLVED_EVENT_NAME,
    CANVAS_COMMIT_EVENT_NAME,
    NOTICE_EVENT_NAME,
    STATUS_ACTIVITY_TYPE,
    SURFACE_ACTION_EVENT_NAME,
    StatusChip,
)
from ara.tui.models import (
    A2UISurfaceItem,
    AppendItemAction,
    AskUserPrompt,
    AskUserRequestedAction,
    AskUserResolvedAction,
    AssistantMessageItem,
    CanvasUpdatedAction,
    ClearTranscriptAction,
    InterruptPrompt,
    InterruptRequestedAction,
    McpAppItem,
    NoticeItem,
    ReasoningItem,
    RunStateChangedAction,
    StatusChipsUpdatedAction,
    ToolCallItem,
    TranscriptItem,
    UIAction,
    UpdateItemAction,
    UsageTotals,
    UsageUpdatedAction,
    UserPromptItem,
)


class TranscriptState:
    """Mutable, typed UI state reduced from an AG-UI 1.0 event stream."""

    def __init__(self) -> None:
        self.items: list[TranscriptItem] = []
        self._by_id: dict[str, TranscriptItem] = {}
        self.is_running: bool = False
        self.active_run_id: str | None = None
        self.usage: UsageTotals = UsageTotals()
        self.status_chips: tuple[StatusChip, ...] = ()
        self.canvas_rev: int = 0
        self.canvas_layout_rev: int = 0
        self.canvas_order: list[str] = []
        self.canvas_user_arranged: bool = False
        self.surfaces_by_id: dict[str, dict[str, Any]] = {}
        self.pending_interrupts: list[InterruptPrompt] = []
        self.pending_ask_user: AskUserPrompt | None = None
        self._active_text_id: str | None = None
        self._active_reasoning_id: str | None = None
        self._active_tool_id: str | None = None

    def get_item(self, item_id: str) -> TranscriptItem | None:
        return self._by_id.get(item_id)

    @property
    def last_assistant_text(self) -> str | None:
        for item in reversed(self.items):
            if isinstance(item, AssistantMessageItem) and item.text.strip():
                return item.text
        return None

    def add_user_prompt(self, text: str, *, item_id: str | None = None) -> list[UIAction]:
        parsed = _parse_surface_action_prompt(text)
        if parsed is not None:
            suffix = " (steer)" if parsed["mode"] == "steer" else ""
            return [
                self._append(
                    NoticeItem(
                        id=item_id or f"sact-{uuid4().hex[:10]}",
                        text=f"↳ {parsed['title']} · {parsed['label']}{suffix}",
                        level="info",
                    )
                )
            ]
        item = UserPromptItem(id=item_id or f"user-{uuid4().hex[:10]}", text=text)
        return [self._append(item)]

    def add_notice(
        self,
        text: str,
        *,
        level: str = "info",
        item_id: str | None = None,
    ) -> list[UIAction]:
        normalized = level if level in ("info", "warning", "error") else "info"
        item = NoticeItem(
            id=item_id or f"notice-{uuid4().hex[:10]}",
            text=text,
            level=normalized,  # type: ignore[arg-type]
        )
        return [self._append(item)]

    def clear_pending_interrupts(self) -> None:
        self.pending_interrupts.clear()

    def clear_pending_ask_user(self) -> None:
        self.pending_ask_user = None

    def _resolve_prompt(self) -> list[UIAction]:
        if self.pending_ask_user is None:
            return []
        self.clear_pending_ask_user()
        return [AskUserResolvedAction()]

    def clear(self, *, keep_pending: bool = False) -> list[UIAction]:
        self.items.clear()
        self._by_id.clear()
        if not keep_pending:
            self.pending_interrupts.clear()
            self.pending_ask_user = None
        self._active_text_id = None
        self._active_reasoning_id = None
        self._active_tool_id = None
        return [ClearTranscriptAction(keep_active_card=keep_pending)]

    def apply(self, event: BaseEvent) -> list[UIAction]:
        """Apply one AG-UI event and return ordered UI actions."""
        match event:
            case RunStartedEvent():
                self.is_running = True
                self.active_run_id = event.run_id
                self.pending_interrupts.clear()
                return [RunStateChangedAction(running=True, run_id=event.run_id)]

            case RunFinishedEvent():
                return self._handle_run_finished(event)

            case RunErrorEvent():
                self.is_running = False
                self.active_run_id = None
                actions = self._resolve_prompt()
                if event.usage:
                    self._accumulate_usage(event.usage)
                    actions.append(UsageUpdatedAction(usage=self.usage.model_copy()))
                msg = f"Error ({event.code}): {event.message}" if event.code else f"Error: {event.message}"
                actions.append(
                    self._append(NoticeItem(id=f"err-{uuid4().hex[:10]}", text=msg, level="error"))
                )
                actions.append(RunStateChangedAction(running=False, run_id=None))
                return actions

            # --- Text messages ---
            case TextMessageStartEvent():
                self._active_text_id = event.message_id
                if event.message_id in self._by_id:
                    return []
                return [self._append(AssistantMessageItem(id=event.message_id))]

            case TextMessageContentEvent():
                return self._append_text_delta(event.message_id, event.delta)

            case TextMessageChunkEvent():
                msg_id = event.message_id or self._active_text_id or f"msg-{uuid4().hex[:10]}"
                self._active_text_id = msg_id
                return self._append_text_delta(msg_id, event.delta or "")

            case TextMessageEndEvent():
                return self._end_text_message(event.message_id)

            # --- Reasoning / Thinking ---
            case ReasoningStartEvent() | ReasoningMessageStartEvent():
                self._active_reasoning_id = event.message_id
                if event.message_id in self._by_id:
                    return []
                return [self._append(ReasoningItem(id=event.message_id, started_at_ms=event.timestamp))]

            case ReasoningMessageContentEvent():
                return self._append_reasoning_delta(
                    event.message_id, event.delta, timestamp=event.timestamp
                )

            case ReasoningMessageChunkEvent():
                msg_id = event.message_id or self._active_reasoning_id or f"reason-{uuid4().hex[:10]}"
                self._active_reasoning_id = msg_id
                return self._append_reasoning_delta(
                    msg_id, event.delta or "", timestamp=event.timestamp
                )

            case ReasoningMessageEndEvent() | ReasoningEndEvent():
                return self._end_reasoning(event.message_id, timestamp=event.timestamp)

            # --- Tool calls ---
            case ToolCallStartEvent():
                self._active_tool_id = event.tool_call_id
                if event.tool_call_id in self._by_id:
                    return []
                item = ToolCallItem(
                    id=event.tool_call_id,
                    name=event.tool_call_name,
                    parent_message_id=event.parent_message_id,
                    subagent_run_id=event.subagent_run_id,
                )
                return [self._append(item)]

            case ToolCallArgsEvent():
                return self._append_tool_args(event.tool_call_id, event.delta)

            case ToolCallChunkEvent():
                actions = []
                tool_id = event.tool_call_id or self._active_tool_id or f"tool-{uuid4().hex[:10]}"
                self._active_tool_id = tool_id
                if tool_id not in self._by_id:
                    item = ToolCallItem(
                        id=tool_id,
                        name=event.tool_call_name or "tool",
                        parent_message_id=event.parent_message_id,
                        subagent_run_id=event.subagent_run_id,
                    )
                    actions.append(self._append(item))
                if event.delta:
                    actions.extend(self._append_tool_args(tool_id, event.delta))
                return actions

            case ToolCallEndEvent():
                item = self._by_id.get(event.tool_call_id)
                if isinstance(item, ToolCallItem):
                    item.args_complete = True
                    return [UpdateItemAction(item_id=item.id, item=item, render_body=True)]
                return []

            case ToolCallResultEvent():
                return self._apply_tool_result(event)

            # --- Activities (MCP Apps, A2UI, compaction, capability deltas) ---
            case ActivitySnapshotEvent():
                return self._handle_activity_snapshot(event)

            case ActivityDeltaEvent():
                return self._handle_activity_delta(event)

            # --- Subagents ---
            case SubagentStartedEvent():
                desc = f": {event.description}" if event.description else ""
                return self.add_notice(f"Subagent started — {event.name}{desc}")

            case SubagentFinishedEvent():
                return self.add_notice(f"Subagent finished ({event.subagent_run_id})")

            case SubagentErrorEvent():
                return self.add_notice(
                    f"Subagent error ({event.subagent_run_id}): {event.message}",
                    level="error",
                )

            # --- Message snapshots (session resume / full state sync) ---
            case MessagesSnapshotEvent():
                return self._apply_messages_snapshot(event)

            # --- Custom events (AskUser bridge) ---
            case CustomEvent():
                return self._handle_custom_event(event)

            case _:
                return []

    def _apply_messages_snapshot(self, event: MessagesSnapshotEvent) -> list[UIAction]:
        """Replace transcript items with a full AG-UI 1.0 `MessagesSnapshotEvent`."""
        actions = self.clear(keep_pending=False)
        for msg in event.messages:
            if isinstance(msg, UserMessage):
                content = msg.content if isinstance(msg.content, str) else str(msg.content)
                if content:
                    parsed = _parse_surface_action_prompt(content)
                    if parsed is not None:
                        suffix = " (steer)" if parsed["mode"] == "steer" else ""
                        actions.append(
                            self._append(
                                NoticeItem(
                                    id=msg.id,
                                    text=f"↳ {parsed['title']} · {parsed['label']}{suffix}",
                                    level="info",
                                )
                            )
                        )
                    else:
                        actions.append(self._append(UserPromptItem(id=msg.id, text=content)))
            elif isinstance(msg, AssistantMessage):
                for call in msg.tool_calls or ():
                    tool_item = ToolCallItem(
                        id=call.id,
                        name=call.function.name,
                        args_raw=call.function.arguments,
                        args_complete=True,
                        parent_message_id=msg.id,
                    )
                    actions.append(self._append(tool_item))
                if msg.content:
                    actions.append(
                        self._append(
                            AssistantMessageItem(id=msg.id, text=str(msg.content), done=True)
                        )
                    )
            elif isinstance(msg, ToolMessage):
                existing = self._by_id.get(msg.tool_call_id)
                if isinstance(existing, ToolCallItem):
                    existing.result = str(msg.content)
                    existing.status = "error" if _looks_like_tool_error(existing.result) else "done"
                    actions.append(
                        UpdateItemAction(item_id=existing.id, item=existing, done=True, render_body=True)
                    )
        return actions

    def _append(self, item: TranscriptItem) -> AppendItemAction:
        self.items.append(item)
        self._by_id[item.id] = item
        return AppendItemAction(item=item)

    def _append_text_delta(self, message_id: str, delta: str) -> list[UIAction]:
        actions: list[UIAction] = []
        item = self._by_id.get(message_id)
        if not isinstance(item, AssistantMessageItem):
            item = AssistantMessageItem(id=message_id)
            actions.append(self._append(item))
        if delta:
            item.text += delta
            actions.append(UpdateItemAction(item_id=item.id, item=item, delta=delta))
        return actions

    def _end_text_message(self, message_id: str) -> list[UIAction]:
        if self._active_text_id == message_id:
            self._active_text_id = None
        item = self._by_id.get(message_id)
        if isinstance(item, AssistantMessageItem) and not item.done:
            item.done = True
            return [UpdateItemAction(item_id=item.id, item=item, done=True)]
        return []

    def _append_reasoning_delta(
        self, message_id: str, delta: str, *, timestamp: int | None
    ) -> list[UIAction]:
        actions: list[UIAction] = []
        item = self._by_id.get(message_id)
        if not isinstance(item, ReasoningItem):
            item = ReasoningItem(id=message_id, started_at_ms=timestamp)
            actions.append(self._append(item))
        if delta:
            item.text += delta
            actions.append(UpdateItemAction(item_id=item.id, item=item, delta=delta))
        return actions

    def _end_reasoning(self, message_id: str, *, timestamp: int | None) -> list[UIAction]:
        if self._active_reasoning_id == message_id:
            self._active_reasoning_id = None
        item = self._by_id.get(message_id)
        if isinstance(item, ReasoningItem) and not item.done:
            item.done = True
            if timestamp is not None:
                item.ended_at_ms = timestamp
            return [UpdateItemAction(item_id=item.id, item=item, done=True)]
        return []

    def _append_tool_args(self, tool_call_id: str, delta: str) -> list[UIAction]:
        actions: list[UIAction] = []
        item = self._by_id.get(tool_call_id)
        if not isinstance(item, ToolCallItem):
            item = ToolCallItem(id=tool_call_id, name="tool")
            actions.append(self._append(item))
        if delta:
            item.args_raw += delta
            # Only update the cheap header preview while args stream; defer syntax highlight until end.
            actions.append(
                UpdateItemAction(item_id=item.id, item=item, delta=delta, render_body=False)
            )
        return actions

    def _apply_tool_result(self, event: ToolCallResultEvent) -> list[UIAction]:
        actions: list[UIAction] = []
        item = self._by_id.get(event.tool_call_id)
        if not isinstance(item, ToolCallItem):
            item = ToolCallItem(id=event.tool_call_id, name="tool")
            actions.append(self._append(item))
        item.args_complete = True
        item.result = event.content
        item.status = "error" if _looks_like_tool_error(event.content) else "done"
        actions.append(UpdateItemAction(item_id=item.id, item=item, done=True, render_body=True))
        return actions

    def _handle_run_finished(self, event: RunFinishedEvent) -> list[UIAction]:
        self.is_running = False
        self.active_run_id = None
        actions = self._resolve_prompt()

        if event.usage:
            self._accumulate_usage(event.usage)
            actions.append(UsageUpdatedAction(usage=self.usage.model_copy()))

        outcome = event.outcome
        if isinstance(outcome, RunFinishedInterruptOutcome) and outcome.interrupts:
            prompts = [
                InterruptPrompt(
                    id=intr.id,
                    reason=intr.reason,
                    message=intr.message or f"Approval required ({intr.id})",
                    tool_call_id=intr.tool_call_id,
                    response_schema=intr.response_schema,
                    metadata=intr.metadata,
                )
                for intr in outcome.interrupts
            ]
            self.pending_interrupts = prompts
            actions.append(InterruptRequestedAction(interrupts=prompts))
        elif isinstance(outcome, RunFinishedCancelledOutcome):
            actions.append(
                self._append(
                    NoticeItem(
                        id=f"cancel-{uuid4().hex[:10]}",
                        text="Run cancelled",
                        level="warning",
                    )
                )
            )

        actions.append(RunStateChangedAction(running=False, run_id=None))
        return actions

    def _accumulate_usage(self, entries: list[Any]) -> None:
        for entry in entries:
            inp = int(getattr(entry, "input_tokens", 0) or 0)
            out = int(getattr(entry, "output_tokens", 0) or 0)
            tot = int(getattr(entry, "total_tokens", 0) or (inp + out))
            reas = int(getattr(entry, "reasoning_tokens", 0) or 0)
            cached = int(getattr(entry, "cached_input_tokens", 0) or 0)
            self.usage.input_tokens += inp
            self.usage.output_tokens += out
            self.usage.total_tokens += tot
            self.usage.reasoning_tokens += reas
            self.usage.cached_input_tokens += cached
            if inp > 0:
                self.usage.last_input_tokens = inp

    def _handle_activity_snapshot(self, event: ActivitySnapshotEvent) -> list[UIAction]:
        activity_type = event.activity_type
        content = event.content if isinstance(event.content, dict) else {"value": event.content}

        if activity_type == "mcp-apps":
            item = McpAppItem(
                id=event.message_id,
                resource_uri=str(content.get("resourceUri") or content.get("resource_uri") or "ui://app"),
                tool_input=content.get("toolInput") if isinstance(content.get("toolInput"), dict) else {},
                result=content.get("result") if isinstance(content.get("result"), dict) else {},
                server_id=str(content["serverId"]) if content.get("serverId") else None,
            )
            return self._upsert_item(item, replace=event.replace)

        if activity_type == "a2ui":
            item = _build_a2ui_item(event.message_id, content)
            return self._upsert_item(item, replace=event.replace)

        if activity_type == STATUS_ACTIVITY_TYPE:
            raw_chips = content.get("chips") if isinstance(content.get("chips"), list) else []
            chips = tuple(StatusChip.model_validate(c) for c in raw_chips if isinstance(c, dict))
            self.status_chips = chips
            return [StatusChipsUpdatedAction(chips=chips)]

        label = _format_activity_notice(activity_type, content)
        if label:
            return self.add_notice(label, item_id=f"act-{event.message_id}")
        return []

    def _handle_activity_delta(self, event: ActivityDeltaEvent) -> list[UIAction]:
        existing = self._by_id.get(event.message_id)
        if isinstance(existing, A2UISurfaceItem):
            patched = _apply_json_patch(existing.raw, event.patch)
            updated = _build_a2ui_item(event.message_id, patched)
            existing.title = updated.title
            existing.components = updated.components
            existing.data = updated.data
            existing.raw = updated.raw
            return [UpdateItemAction(item_id=existing.id, item=existing)]
        return []

    def canvas_tiles(self) -> list[A2UISurfaceItem]:
        """Return ordered live Canvas tiles as `A2UISurfaceItem`s."""
        out: list[A2UISurfaceItem] = []
        for iid in self.canvas_order:
            rec = self.surfaces_by_id.get(iid)
            if rec and rec.get("placement") == "canvas":
                out.append(_surface_record_to_item(rec))
        return out

    def hydrate_surfaces(self, proj: dict[str, Any] | None) -> list[UIAction]:
        """Hydrate Canvas & inline surfaces from a server snapshot projection."""
        self.surfaces_by_id = {}
        self.canvas_order = []
        self.canvas_rev = 0
        self.canvas_layout_rev = 0
        self.canvas_user_arranged = False
        actions: list[UIAction] = []
        if not isinstance(proj, dict):
            return [CanvasUpdatedAction(tile_count=0, reveal_hint="none")]

        self.canvas_rev = int(proj.get("canvasRev") or 0)
        layout = proj.get("layout") if isinstance(proj.get("layout"), dict) else {}
        self.canvas_order = [str(x) for x in (layout.get("order") or []) if isinstance(x, str)]
        self.canvas_layout_rev = int(layout.get("layoutRev") or 0)
        self.canvas_user_arranged = bool(layout.get("userArranged"))

        raw_surfaces = proj.get("surfaces") if isinstance(proj.get("surfaces"), list) else []
        for rec in raw_surfaces:
            if not isinstance(rec, dict) or not rec.get("instanceId"):
                continue
            iid = str(rec["instanceId"])
            self.surfaces_by_id[iid] = deepcopy(rec)
            placement = rec.get("placement")
            if placement == "inline":
                actions.extend(self._upsert_item(_surface_record_to_item(rec), replace=True))
            elif rec.get("anchor"):
                item = _surface_record_to_item(rec)
                item.promoted = True
                actions.extend(self._upsert_item(item, replace=True))

        actions.append(CanvasUpdatedAction(tile_count=len(self.canvas_tiles()), reveal_hint="none"))
        return actions

    def _apply_canvas_commit(self, value: dict[str, Any]) -> list[UIAction]:
        rev = value.get("canvasRev")
        if not isinstance(rev, int) or rev <= self.canvas_rev:
            return []
        has_gap = rev > self.canvas_rev + 1
        self.canvas_rev = rev

        layout = value.get("layout")
        if isinstance(layout, dict):
            self.canvas_order = [str(x) for x in (layout.get("order") or []) if isinstance(x, str)]
            self.canvas_layout_rev = int(layout.get("layoutRev") or 0)
            self.canvas_user_arranged = bool(layout.get("userArranged"))

        changed: list[dict[str, Any]] = []
        if isinstance(value.get("surface"), dict):
            changed.append(value["surface"])
        if isinstance(value.get("surfaces"), list):
            for rec in value["surfaces"]:
                if isinstance(rec, dict):
                    changed.append(rec)

        actions: list[UIAction] = []
        op = str(value.get("op") or "")
        for rec in changed:
            iid = str(rec.get("instanceId") or "")
            if not iid:
                continue
            self.surfaces_by_id[iid] = deepcopy(rec)
            placement = str(rec.get("placement") or "")
            if placement == "inline":
                item = _surface_record_to_item(rec)
                actions.extend(self._upsert_item(item, replace=True))
            elif op == "promote" or (rec.get("anchor") and (placement == "canvas" or placement == "removed")):
                item = _surface_record_to_item(rec)
                item.promoted = True
                if item.id in self._by_id:
                    actions.extend(self._upsert_item(item, replace=True))

        reveal_hint = str(value.get("revealHint") or "none")
        actions.append(
            CanvasUpdatedAction(
                tile_count=len(self.canvas_tiles()),
                reveal_hint=reveal_hint,
                needs_resync=has_gap,
            )
        )
        return actions

    def _handle_custom_event(self, event: CustomEvent) -> list[UIAction]:
        if event.name == CANVAS_COMMIT_EVENT_NAME and isinstance(event.value, dict):
            return self._apply_canvas_commit(event.value)
        if event.name == SURFACE_ACTION_EVENT_NAME and isinstance(event.value, dict):
            title = str(event.value.get("title") or event.value.get("surfaceId") or "Surface")
            label = str(event.value.get("label") or event.value.get("actionId") or "action")
            mode = str(event.value.get("mode") or "turn")
            suffix = " (steer)" if mode == "steer" else ""
            return self.add_notice(f"↳ {title} · {label}{suffix}", level="info")
        if event.name == ASK_USER_EVENT_NAME and isinstance(event.value, dict):
            prompt = AskUserPrompt.model_validate(event.value)
            self.pending_ask_user = prompt
            return [AskUserRequestedAction(prompt=prompt)]
        if event.name == ASK_USER_RESOLVED_EVENT_NAME and isinstance(event.value, dict):
            if self.pending_ask_user and event.value.get("request_id") == self.pending_ask_user.request_id:
                return self._resolve_prompt()
        if event.name == NOTICE_EVENT_NAME and isinstance(event.value, dict):
            text = str(event.value.get("text") or "").strip()
            level = str(event.value.get("level") or "info")
            if text:
                return self.add_notice(text, level=level)
        return []

    def _upsert_item(self, item: TranscriptItem, *, replace: bool) -> list[UIAction]:
        if item.id in self._by_id:
            if not replace:
                return []
            idx = next(i for i, existing in enumerate(self.items) if existing.id == item.id)
            self.items[idx] = item
            self._by_id[item.id] = item
            return [UpdateItemAction(item_id=item.id, item=item)]
        return [self._append(item)]


_SURFACE_ACTION_PREFIX = "[[ara:surface-action "


def _parse_surface_action_prompt(content: str) -> dict[str, str] | None:
    if not content.startswith(_SURFACE_ACTION_PREFIX):
        return None
    end_idx = content.find("]]")
    if end_idx < 0:
        return None
    raw_json = content[len(_SURFACE_ACTION_PREFIX) : end_idx].strip()
    try:
        import json

        parsed = json.loads(raw_json)
    except Exception:
        return None
    if not isinstance(parsed, dict):
        return None
    action_id = str(parsed.get("actionId") or "")
    surface_id = str(parsed.get("surfaceId") or "")
    if not action_id and not surface_id:
        return None
    return {
        "title": str(parsed.get("title") or surface_id or "Surface"),
        "label": str(parsed.get("label") or action_id or "Action"),
        "mode": "steer" if parsed.get("mode") == "steer" else "turn",
    }


def _surface_record_to_item(rec: dict[str, Any]) -> A2UISurfaceItem:
    payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
    components = payload.get("components") if isinstance(payload.get("components"), list) else []
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    title = payload.get("title")
    placement = str(rec.get("placement") or "inline")
    if placement not in ("inline", "canvas", "removed"):
        placement = "inline"
    size = str(rec.get("size") or "normal")
    if size not in ("compact", "normal", "wide"):
        size = "normal"
    instance_id = str(rec.get("instanceId") or "") or None
    surface_id = str(rec.get("surfaceId") or "") or None
    return A2UISurfaceItem(
        id=instance_id or surface_id or "surface",
        surface_id=surface_id,
        instance_id=instance_id,
        placement=placement,  # type: ignore[arg-type]
        size=size,  # type: ignore[arg-type]
        stale=bool(rec.get("stale")),
        title=str(title) if title is not None else None,
        components=[c for c in components if isinstance(c, dict)],
        data=data,
        raw=deepcopy(payload),
        last_interaction=rec.get("lastInteraction") if isinstance(rec.get("lastInteraction"), dict) else None,
    )


def _build_a2ui_item(item_id: str, content: dict[str, Any]) -> A2UISurfaceItem:
    raw = deepcopy(content)
    components = raw.get("components")
    if not isinstance(components, list):
        components = []
    data = raw.get("data")
    if not isinstance(data, dict):
        data = {}
    title = raw.get("title")
    return A2UISurfaceItem(
        id=item_id,
        title=str(title) if title is not None else None,
        components=[c for c in components if isinstance(c, dict)],
        data=data,
        raw=raw,
    )


def _format_activity_notice(activity_type: str, content: dict[str, Any]) -> str | None:
    if activity_type == "compaction":
        return "Context compacted"
    if activity_type == "capability_load_delta":
        loaded = content.get("loaded") or content.get("capabilities")
        if isinstance(loaded, list) and loaded:
            return f"Loaded capabilities: {', '.join(str(x) for x in loaded)}"
        return "Capabilities updated"
    if activity_type == "enqueued_messages":
        return "Queued follow-up delivered"
    if activity_type == "tool_availability_delta":
        return "Available tools updated"
    return None


def _looks_like_tool_error(content: str) -> bool:
    stripped = content.lstrip()
    return stripped.startswith(("Error:", "ToolError:", "Denied:", "Cancelled"))


def _apply_json_patch(doc: dict[str, Any], ops: list[Any]) -> dict[str, Any]:
    """Minimal RFC 6902 patch applier (`add`, `replace`, `remove`) for A2UI deltas."""
    result = deepcopy(doc)
    for op_item in ops:
        if hasattr(op_item, "model_dump"):
            op_dict = op_item.model_dump()
        elif isinstance(op_item, dict):
            op_dict = op_item
        else:
            continue
        op = op_dict.get("op")
        path = op_dict.get("path", "")
        if not isinstance(path, str) or not path.startswith("/"):
            continue
        tokens = [
            seg.replace("~1", "/").replace("~0", "~")
            for seg in path.lstrip("/").split("/")
        ]
        if not tokens:
            continue
        parent: Any = result
        for seg in tokens[:-1]:
            if isinstance(parent, dict):
                parent = parent.setdefault(seg, {})
            elif isinstance(parent, list) and seg.isdigit():
                parent = parent[int(seg)]
            else:
                parent = None
                break
        if parent is None:
            continue
        leaf = tokens[-1]
        value = deepcopy(op_dict.get("value"))
        if op in ("add", "replace"):
            if isinstance(parent, dict):
                parent[leaf] = value
            elif isinstance(parent, list):
                if leaf == "-":
                    parent.append(value)
                elif leaf.isdigit():
                    idx = int(leaf)
                    if op == "add":
                        parent.insert(idx, value)
                    elif 0 <= idx < len(parent):
                        parent[idx] = value
        elif op == "remove":
            if isinstance(parent, dict):
                parent.pop(leaf, None)
            elif isinstance(parent, list) and leaf.isdigit():
                idx = int(leaf)
                if 0 <= idx < len(parent):
                    parent.pop(idx)
    return result
