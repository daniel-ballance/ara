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

from pydantic_core import from_json

from ag_ui.core import (
    ActivityDeltaEvent,
    ActivityMessage,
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
    A2UI_ACTIVITY_TYPE,
    A2UI_OPERATIONS_KEY,
    ASK_USER_EVENT_NAME,
    ASK_USER_RESOLVED_EVENT_NAME,
    BASIC_CATALOG_ID,
    CANVAS_COMMIT_EVENT_NAME,
    NOTICE_EVENT_NAME,
    STATUS_ACTIVITY_TYPE,
    StatusChip,
    build_create_surface,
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
    RemoveItemAction,
    RunStateChangedAction,
    StatusChipsUpdatedAction,
    ToolCallItem,
    TranscriptItem,
    UIAction,
    UpdateItemAction,
    UsageTotals,
    UsageUpdatedAction,
    UserAttachmentSummary,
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
        self.active_thread_id: str | None = None
        self.canvas_needs_resync = False
        self.canvas_rev: int = 0
        self.canvas_layout_rev: int = 0
        self.canvas_order: list[str] = []
        self.canvas_pages: list[dict[str, Any]] = [{"id": "main", "title": "Main", "order": []}]
        self.active_canvas_page_id: str = "main"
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

    def add_user_prompt(
        self,
        text: str,
        *,
        item_id: str | None = None,
        attachments: list[UserAttachmentSummary] | None = None,
    ) -> list[UIAction]:
        parsed = _parse_surface_action_prompt(text)
        if parsed is not None and not attachments:
            suffix = " (steer)" if parsed["mode"] == "steer" else ""
            return [
                self._append(
                    NoticeItem(
                        id=item_id or f"sact-{uuid4().hex[:10]}",
                        text=f"↳ {parsed['title']} · {parsed['label']}{suffix}",
                        starts_turn=parsed["mode"] == "turn",
                        level="info",
                    )
                )
            ]
        item = UserPromptItem(
            id=item_id or f"user-{uuid4().hex[:10]}",
            text=text,
            attachments=list(attachments or ()),
        )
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

    def clear(
        self, *, keep_pending: bool = False, keep_active_text: bool = False, reset_canvas: bool = False
    ) -> list[UIAction]:
        active = self._by_id.get(self._active_text_id) if keep_active_text else None
        self.items.clear()
        self._by_id.clear()
        if isinstance(active, AssistantMessageItem):
            self.items.append(active)
            self._by_id[active.id] = active
        if not keep_pending:
            self.pending_interrupts.clear()
            self.pending_ask_user = None
        if active is None:
            self._active_text_id = None
        self._active_reasoning_id = None
        self._active_tool_id = None
        actions: list[UIAction] = [ClearTranscriptAction(keep_active_card=keep_pending)]
        if reset_canvas:
            actions.extend(self.hydrate_surfaces(None))
        return actions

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
                # A failed run never sends tool results; don't leave blocks amber forever.
                actions.extend(self.settle_tools("Interrupted: the run failed"))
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
                if isinstance(msg.content, str):
                    if msg.content:
                        parsed = _parse_surface_action_prompt(msg.content)
                        if parsed is not None:
                            suffix = " (steer)" if parsed["mode"] == "steer" else ""
                            actions.append(
                                self._append(
                                    NoticeItem(
                                        id=msg.id,
                                        text=f"↳ {parsed['title']} · {parsed['label']}{suffix}",
                                        starts_turn=parsed["mode"] == "turn",
                                        level="info",
                                    )
                                )
                            )
                        else:
                            actions.append(self._append(UserPromptItem(id=msg.id, text=msg.content)))
                elif isinstance(msg.content, list):
                    texts: list[str] = []
                    att_summaries: list[UserAttachmentSummary] = []
                    for part in msg.content:
                        ptype = getattr(part, "type", None)
                        if ptype == "text":
                            t = getattr(part, "text", "")
                            if isinstance(t, str) and t:
                                texts.append(t)
                        else:
                            meta = getattr(part, "metadata", None)
                            meta_dict = meta if isinstance(meta, dict) else {}
                            src = getattr(part, "source", None)
                            mime = str(
                                getattr(src, "mime_type", None)
                                or getattr(part, "mime_type", None)
                                or "application/octet-stream"
                            )
                            kind = ptype if ptype in ("image", "audio", "video", "document") else "document"
                            fname = (
                                str(meta_dict.get("filename") or meta_dict.get("name") or "").strip()
                                or f"{kind} ({mime})"
                            )
                            size_val = meta_dict.get("sizeBytes")
                            size_bytes = int(size_val) if isinstance(size_val, int) else None
                            if size_bytes is None and getattr(src, "type", None) == "data":
                                val = getattr(src, "value", "")
                                if isinstance(val, str) and val:
                                    size_bytes = max(0, (len(val.strip()) * 3) // 4)
                            att_summaries.append(
                                UserAttachmentSummary(
                                    kind=kind,  # type: ignore[arg-type]
                                    name=fname,
                                    mime_type=mime,
                                    size_bytes=size_bytes,
                                )
                            )
                    joined_text = "\n\n".join(texts)
                    if joined_text or att_summaries:
                        actions.append(
                            self._append(
                                UserPromptItem(
                                    id=msg.id,
                                    text=joined_text,
                                    attachments=att_summaries,
                                )
                            )
                        )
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
            elif isinstance(msg, ActivityMessage) or getattr(msg, "activity_type", None) == A2UI_ACTIVITY_TYPE:
                act_type = getattr(msg, "activity_type", None)
                act_content = getattr(msg, "content", None)
                if act_type == A2UI_ACTIVITY_TYPE and isinstance(act_content, dict):
                    actions.extend(
                        self._handle_a2ui_snapshot(msg.id, act_content, replace=True)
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
            actions.extend(self.settle_tools("Cancelled by the user"))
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

    def settle_tools(self, reason: str) -> list[UIAction]:
        actions = []
        for item in self.items:
            if isinstance(item, ToolCallItem) and item.status == "running":
                item.status = "error"
                item.args_complete = True
                item.result = reason
                actions.append(UpdateItemAction(item_id=item.id, item=item, done=True, render_body=True))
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

        if activity_type == A2UI_ACTIVITY_TYPE:
            return self._handle_a2ui_snapshot(event.message_id, content, replace=event.replace)

        if activity_type == STATUS_ACTIVITY_TYPE:
            raw_chips = content.get("chips") if isinstance(content.get("chips"), list) else []
            chips = tuple(StatusChip.model_validate(c) for c in raw_chips if isinstance(c, dict))
            self.status_chips = chips
            return [StatusChipsUpdatedAction(chips=chips)]

        label = _format_activity_notice(activity_type, content)
        if label:
            return self.add_notice(label, item_id=f"act-{event.message_id}")
        return []

    def _handle_a2ui_snapshot(
        self,
        surface_id: str,
        content: dict[str, Any],
        *,
        replace: bool,
    ) -> list[UIAction]:
        raw_ops = content.get(A2UI_OPERATIONS_KEY)
        ops = [deepcopy(op) for op in raw_ops if isinstance(op, dict)] if isinstance(raw_ops, list) else []
        if not ops:
            return []

        # Determine lifecycle state from the canonical A2UI v1.0 operation list.
        last_create_idx = -1
        last_delete_idx = -1
        catalog_id = BASIC_CATALOG_ID
        for idx, op in enumerate(ops):
            if isinstance(op.get("createSurface"), dict):
                last_create_idx = idx
                cid = op["createSurface"].get("catalogId")
                if isinstance(cid, str) and cid:
                    catalog_id = cid
            elif isinstance(op.get("deleteSurface"), dict):
                last_delete_idx = idx

        # Trailing deleteSurface removes the surface from the transcript.
        if last_delete_idx > last_create_idx:
            existing = self._by_id.pop(surface_id, None)
            if existing is not None:
                self.items = [it for it in self.items if it.id != surface_id]
                return [RemoveItemAction(item_id=surface_id)]
            return []

        existing = self._by_id.get(surface_id)
        if isinstance(existing, A2UISurfaceItem):
            if not replace and last_create_idx < 0:
                # Preserve existing content per AG-UI `replace=False` if no createSurface;
                # still support incremental op batches when sent explicitly.
                existing.operations = [*existing.operations, *ops]
                existing.revision += 1
                return [UpdateItemAction(item_id=existing.id, item=existing)]
            if not replace:
                return []
            next_rev = existing.revision + 1
        else:
            next_rev = 1

        item = A2UISurfaceItem(
            id=surface_id,
            catalog_id=catalog_id,
            operations=ops,
            revision=next_rev,
        )
        return self._upsert_item(item, replace=True)

    def _handle_activity_delta(self, event: ActivityDeltaEvent) -> list[UIAction]:
        return []

    def canvas_tile_count(self) -> int:
        return sum(self.surfaces_by_id.get(iid, {}).get("placement") == "canvas" for iid in self.canvas_order)

    def canvas_tiles(self) -> list[A2UISurfaceItem]:
        """Return ordered live Canvas tiles across all pages as A2UI items."""
        tiles = []
        for iid in self.canvas_order:
            rec = self.surfaces_by_id.get(iid)
            if rec and rec.get("placement") == "canvas":
                item = _try_surface_record_to_item(rec)
                if item is not None:
                    tiles.append(item)
        return tiles

    def resolved_active_page_id(self) -> str:
        ids = [p["id"] for p in self.canvas_pages if isinstance(p.get("id"), str)]
        if self.active_canvas_page_id in ids:
            return self.active_canvas_page_id
        return ids[0] if ids else "main"

    def select_canvas_page(self, page_id: str) -> bool:
        target = page_id.strip().lower()
        for p in self.canvas_pages:
            if p.get("id") == target:
                self.active_canvas_page_id = target
                return True
        return False

    def active_page_canvas_tiles(self) -> list[A2UISurfaceItem]:
        """Return ordered live Canvas tiles for the currently selected page."""
        pid = self.resolved_active_page_id()
        page = next((p for p in self.canvas_pages if p.get("id") == pid), None)
        if page is None:
            return self.canvas_tiles()
        tiles = []
        for iid in page.get("order") or []:
            rec = self.surfaces_by_id.get(iid)
            if rec and rec.get("placement") == "canvas":
                item = _try_surface_record_to_item(rec)
                if item is not None:
                    tiles.append(item)
        return tiles

    def _sync_pages_from_layout(self, layout: dict[str, Any]) -> None:
        raw_pages = layout.get("pages")
        if isinstance(raw_pages, list) and raw_pages:
            pages = [
                {
                    "id": str(p.get("id") or "main"),
                    "title": str(p.get("title") or p.get("id") or "Main"),
                    "order": [str(x) for x in (p.get("order") or []) if isinstance(x, str)],
                }
                for p in raw_pages
                if isinstance(p, dict) and p.get("id")
            ]
            self.canvas_pages = pages or [{"id": "main", "title": "Main", "order": list(self.canvas_order)}]
        else:
            self.canvas_pages = [{"id": "main", "title": "Main", "order": list(self.canvas_order)}]
        self.active_canvas_page_id = self.resolved_active_page_id()

    def _insert_anchored_surface(self, item: A2UISurfaceItem, rec: dict[str, Any]) -> UIAction:
        anchor = rec.get("anchor")
        index = len(self.items)
        if isinstance(anchor, dict):
            tool_id = anchor.get("toolCallId")
            turn = anchor.get("turnIndex")
            if tool_id:
                for i, existing in enumerate(self.items):
                    if existing.id == tool_id and isinstance(existing, ToolCallItem):
                        index = i + 1
                        while index < len(self.items) and isinstance(self.items[index], A2UISurfaceItem):
                            index += 1
                        break
            elif isinstance(turn, int) and turn >= 0:
                boundaries = [
                    i for i, existing in enumerate(self.items)
                    if isinstance(existing, UserPromptItem)
                    or (isinstance(existing, NoticeItem) and existing.starts_turn)
                ]
                if turn < len(boundaries):
                    index = boundaries[turn]
        before = self.items[index].id if index < len(self.items) else None
        self.items.insert(index, item)
        self._by_id[item.id] = item
        return AppendItemAction(item=item, before_item_id=before)

    def cached_surface_projection(self) -> dict[str, Any]:
        return {
            "canvasRev": self.canvas_rev,
            "layout": {
                "order": self.canvas_order,
                "pages": deepcopy(self.canvas_pages),
                "layoutRev": self.canvas_layout_rev,
                "userArranged": self.canvas_user_arranged,
            },
            "surfaces": list(self.surfaces_by_id.values()),
        }

    def hydrate_surfaces(self, proj: dict[str, Any] | None, *, authoritative: bool = True) -> list[UIAction]:
        """Hydrate Canvas and inline surfaces from a server snapshot projection."""
        if proj is not None:
            rev = proj.get("canvasRev", 0)
            tid = proj.get("threadId")
            if (tid is not None and self.active_thread_id is not None and tid != self.active_thread_id):
                return []
            if not isinstance(rev, int) or rev < self.canvas_rev:
                return []
        else:
            rev = 0
        self.canvas_rev = rev
        if authoritative:
            self.canvas_needs_resync = False
        layout = (proj or {}).get("layout")
        if not isinstance(layout, dict):
            layout = {}
        self.canvas_order = [x for x in (layout.get("order") or []) if isinstance(x, str)]
        self.canvas_layout_rev = int(layout.get("layoutRev") or 0)
        self.canvas_user_arranged = bool(layout.get("userArranged"))
        self._sync_pages_from_layout(layout)

        raw_surfaces = (proj or {}).get("surfaces")
        self.surfaces_by_id = {
            rec["instanceId"]: deepcopy(rec)
            for rec in raw_surfaces
            if isinstance(rec, dict) and isinstance(rec.get("instanceId"), str)
        } if isinstance(raw_surfaces, list) else {}

        inline_items = {}
        for iid, rec in self.surfaces_by_id.items():
            if rec.get("placement") == "inline" or rec.get("anchor"):
                item = _try_surface_record_to_item(rec)
                if item is not None:
                    item.promoted = item.placement != "inline"
                    inline_items[iid] = item
        actions: list[UIAction] = []
        for existing in list(self.items):
            if (isinstance(existing, A2UISurfaceItem) and existing.instance_id is not None
                    and existing.id not in inline_items):
                self.items.remove(existing)
                self._by_id.pop(existing.id, None)
                actions.append(RemoveItemAction(item_id=existing.id))
        for iid, item in inline_items.items():
            if iid in self._by_id:
                actions.extend(self._upsert_item(item, replace=True))
            else:
                actions.append(self._insert_anchored_surface(item, self.surfaces_by_id[iid]))

        actions.append(CanvasUpdatedAction(tile_count=self.canvas_tile_count(), reveal_hint="none"))
        return actions

    def _apply_canvas_commit(self, value: dict[str, Any]) -> list[UIAction]:
        commit_tid = value.get("threadId")
        if commit_tid is not None and commit_tid != self.active_thread_id:
            return []
        rev = value.get("canvasRev")
        if not isinstance(rev, int) or rev <= self.canvas_rev:
            return []
        self.canvas_needs_resync |= rev > self.canvas_rev + 1
        self.canvas_rev = rev

        layout = value.get("layout")
        if isinstance(layout, dict):
            self.canvas_order = [str(x) for x in (layout.get("order") or []) if isinstance(x, str)]
            self.canvas_layout_rev = int(layout.get("layoutRev") or 0)
            self.canvas_user_arranged = bool(layout.get("userArranged"))
            self._sync_pages_from_layout(layout)

        reveal_page_id = value.get("revealPageId")
        if isinstance(reveal_page_id, str) and reveal_page_id:
            self.select_canvas_page(reveal_page_id)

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
                item = _try_surface_record_to_item(rec)
                if item is not None:
                    actions.extend(self._upsert_item(item, replace=True))
            elif op == "promote" or (rec.get("anchor") and (placement == "canvas" or placement == "removed")):
                item = _try_surface_record_to_item(rec)
                if item is not None:
                    item.promoted = True
                    if item.id in self._by_id:
                        actions.extend(self._upsert_item(item, replace=True))
            elif placement == "removed" and iid in self._by_id:
                self.items.remove(self._by_id.pop(iid))
                actions.append(RemoveItemAction(item_id=iid))

        reveal_hint = str(value.get("revealHint") or "none")
        actions.append(
            CanvasUpdatedAction(
                tile_count=self.canvas_tile_count(),
                reveal_hint=reveal_hint,
                needs_resync=self.canvas_needs_resync,
            )
        )
        return actions

    def _handle_custom_event(self, event: CustomEvent) -> list[UIAction]:
        if event.name == CANVAS_COMMIT_EVENT_NAME and isinstance(event.value, dict):
            return self._apply_canvas_commit(event.value)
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
    header = content.partition("\n")[0].rstrip("\r")
    if not header.endswith("]]"):
        return None
    raw_json = header[len(_SURFACE_ACTION_PREFIX):-2].strip()
    try:
        parsed = from_json(raw_json)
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


def _try_surface_record_to_item(rec: dict[str, Any]) -> A2UISurfaceItem | None:
    try:
        return _surface_record_to_item(rec)
    except (TypeError, ValueError, KeyError):
        return None


def _surface_record_to_item(rec: dict[str, Any]) -> A2UISurfaceItem:
    payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
    components = [c for c in (payload.get("components") or []) if isinstance(c, dict)]
    data_model = (
        payload.get("dataModel")
        if isinstance(payload.get("dataModel"), dict)
        else (payload.get("data") if isinstance(payload.get("data"), dict) else {})
    )
    catalog_id = str(payload.get("catalogId") or BASIC_CATALOG_ID)
    send_data_model = bool(payload.get("sendDataModel"))
    title = payload.get("title")
    placement = str(rec.get("placement") or "inline")
    if placement not in ("inline", "canvas", "removed"):
        placement = "inline"
    size = str(rec.get("size") or "normal")
    if size not in ("compact", "normal", "wide"):
        size = "normal"
    instance_id = str(rec.get("instanceId") or "") or None
    surface_id = str(rec.get("surfaceId") or "") or None
    effective_sid = surface_id or instance_id or "surface"
    operations: list[dict[str, Any]] = []
    if components:
        operations.append(
            build_create_surface(
                effective_sid,
                catalog_id=catalog_id,
                components=deepcopy(components),
                data_model=deepcopy(data_model) if data_model else None,
                send_data_model=send_data_model,
                validate=False,
            )
        )
    rev_raw = rec.get("contentRev")
    revision = int(rev_raw) if isinstance(rev_raw, int) and rev_raw > 0 else 1
    return A2UISurfaceItem(
        id=instance_id or effective_sid,
        catalog_id=catalog_id,
        operations=operations,
        revision=revision,
        surface_id=effective_sid,
        instance_id=instance_id,
        placement=placement,  # type: ignore[arg-type]
        size=size,  # type: ignore[arg-type]
        stale=bool(rec.get("stale")),
        title=str(title) if title is not None else None,
        last_interaction=rec.get("lastInteraction") if isinstance(rec.get("lastInteraction"), dict) else None,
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
    if stripped.startswith((
        "Error:", "ToolError:", "Denied:", "Cancelled", "RuntimeError:",
        "Runtime error:", "Type error in code:", "Path not found:", "The tool call was interrupted",
    )):
        return True
    if stripped.startswith("{"):
        try:
            result = from_json(stripped)
        except ValueError:
            return False
        return isinstance(result, dict) and bool(result.get("exit_code"))
    return False
