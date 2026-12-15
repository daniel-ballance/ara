"""Pure AG-UI 1.0 event reducer driving Ara's Textual TUI.

This module intentionally avoids any Textual imports so every protocol edge
case (streaming chunks, reasoning, tool calls, interrupts, MCP Apps, A2UI
snapshots/patches, subagents, errors, and cancellation) is deterministically
unit-tested in isolation.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Literal
from uuid import uuid4

from ag_ui import core as ag
from ag_ui.core import BaseEvent
from pydantic_core import from_json

from ara.core import StatusChip
from ara.core.protocol import (
    A2UI_ACTIVITY_TYPE,
    A2UI_OPERATIONS_KEY,
    ASK_USER_EVENT_NAME,
    ASK_USER_RESOLVED_EVENT_NAME,
    BASIC_CATALOG_ID,
    CANVAS_COMMIT_EVENT_NAME,
    NOTICE_EVENT_NAME,
    STATUS_ACTIVITY_TYPE,
    parse_surface_action_prompt,
)
from ara.tui import models as m
from ara.tui.canvas_state import CanvasStateMixin


class TranscriptState(CanvasStateMixin):
    """Mutable, typed UI state reduced from an AG-UI 1.0 event stream."""

    def __init__(self) -> None:
        self.items: list[m.TranscriptItem] = []
        self._by_id: dict[str, m.TranscriptItem] = {}
        self.is_running: bool = False
        self.active_run_id: str | None = None
        self.usage: m.UsageTotals = m.UsageTotals()
        self.status_chips: tuple[StatusChip, ...] = ()
        self._init_canvas_state()
        self.pending_interrupts: list[m.InterruptPrompt] = []
        self.pending_ask_user: m.AskUserPrompt | None = None
        self._active_text_id: str | None = None
        self._active_reasoning_id: str | None = None
        self._active_tool_id: str | None = None

    def get_item(self, item_id: str) -> m.TranscriptItem | None:
        return self._by_id.get(item_id)

    @property
    def last_assistant_text(self) -> str | None:
        for item in reversed(self.items):
            if isinstance(item, m.AssistantMessageItem) and item.text.strip():
                return item.text
        return None

    def add_user_prompt(
        self,
        text: str,
        *,
        item_id: str | None = None,
        attachments: list[m.UserAttachmentSummary] | None = None,
    ) -> list[m.UIAction]:
        parsed = _parse_surface_action_chip(text)
        if parsed is not None and not attachments:
            suffix = " (steer)" if parsed["mode"] == "steer" else ""
            return [
                self._append(
                    m.NoticeItem(
                        id=item_id or f"sact-{uuid4().hex[:10]}",
                        text=f"↳ {parsed['title']} · {parsed['label']}{suffix}",
                        starts_turn=parsed["mode"] == "turn",
                        level="info",
                    )
                )
            ]
        item = m.UserPromptItem(
            id=item_id or f"user-{uuid4().hex[:10]}",
            text=text,
            attachments=list(attachments or ()),
        )
        return [self._append(item)]

    def add_notice(self, text: str, *, level: str = "info", item_id: str | None = None) -> list[m.UIAction]:
        normalized: Literal["info", "warning", "error"] = (
            level if level in ("info", "warning", "error") else "info"
        )
        item = m.NoticeItem(
            id=item_id or f"notice-{uuid4().hex[:10]}",
            text=text,
            level=normalized,
        )
        return [self._append(item)]

    def clear_pending_interrupts(self) -> None:
        self.pending_interrupts.clear()

    def clear_pending_ask_user(self) -> None:
        self.pending_ask_user = None

    def _resolve_prompt(self) -> list[m.UIAction]:
        if self.pending_ask_user is None:
            return []
        self.clear_pending_ask_user()
        return [m.AskUserResolvedAction()]

    def clear(
        self, *, keep_pending: bool = False, keep_active_text: bool = False, reset_canvas: bool = False
    ) -> list[m.UIAction]:
        active = self._by_id.get(self._active_text_id) if keep_active_text and self._active_text_id else None
        self.items.clear()
        self._by_id.clear()
        if isinstance(active, m.AssistantMessageItem):
            self.items.append(active)
            self._by_id[active.id] = active
        if not keep_pending:
            self.pending_interrupts.clear()
            self.pending_ask_user = None
        if active is None:
            self._active_text_id = None
        self._active_reasoning_id = None
        self._active_tool_id = None
        actions: list[m.UIAction] = [m.ClearTranscriptAction(keep_active_card=keep_pending)]
        if reset_canvas:
            actions.extend(self.hydrate_surfaces(None))
        return actions

    def apply(self, event: BaseEvent) -> list[m.UIAction]:
        """Apply one AG-UI event and return ordered UI actions."""
        match event:
            case ag.RunStartedEvent():
                self.is_running = True
                self.active_run_id = event.run_id
                self.pending_interrupts.clear()
                return [m.RunStateChangedAction(running=True, run_id=event.run_id)]

            case ag.RunFinishedEvent():
                return self._handle_run_finished(event)

            case ag.RunErrorEvent():
                self.is_running = False
                self.active_run_id = None
                actions = self._resolve_prompt()
                if event.usage:
                    self._accumulate_usage(event.usage)
                    actions.append(m.UsageUpdatedAction(usage=self.usage.model_copy()))
                actions.extend(self.settle_tools("Interrupted: the run failed"))
                msg = f"Error ({event.code}): {event.message}" if event.code else f"Error: {event.message}"
                actions.append(self._append(m.NoticeItem(id=f"err-{uuid4().hex[:10]}", text=msg, level="error")))
                actions.append(m.RunStateChangedAction(running=False, run_id=None))
                return actions

            # --- Text messages ---
            case ag.TextMessageStartEvent():
                self._active_text_id = event.message_id
                return [] if event.message_id in self._by_id else [self._append(m.AssistantMessageItem(id=event.message_id))]

            case ag.TextMessageContentEvent():
                return self._append_text_delta(event.message_id, event.delta)

            case ag.TextMessageChunkEvent():
                msg_id = event.message_id or self._active_text_id or f"msg-{uuid4().hex[:10]}"
                self._active_text_id = msg_id
                return self._append_text_delta(msg_id, event.delta or "")

            case ag.TextMessageEndEvent():
                return self._end_text_message(event.message_id)

            # --- Reasoning / Thinking ---
            case ag.ReasoningStartEvent() | ag.ReasoningMessageStartEvent():
                self._active_reasoning_id = event.message_id
                if event.message_id in self._by_id:
                    return []
                return [self._append(m.ReasoningItem(id=event.message_id, started_at_ms=event.timestamp))]

            case ag.ReasoningMessageContentEvent():
                return self._append_reasoning_delta(event.message_id, event.delta, timestamp=event.timestamp)

            case ag.ReasoningMessageChunkEvent():
                msg_id = event.message_id or self._active_reasoning_id or f"reason-{uuid4().hex[:10]}"
                self._active_reasoning_id = msg_id
                return self._append_reasoning_delta(msg_id, event.delta or "", timestamp=event.timestamp)

            case ag.ReasoningMessageEndEvent() | ag.ReasoningEndEvent():
                return self._end_reasoning(event.message_id, timestamp=event.timestamp)

            # --- Tool calls ---
            case ag.ToolCallStartEvent():
                self._active_tool_id = event.tool_call_id
                if event.tool_call_id in self._by_id:
                    return []
                return [
                    self._append(
                        m.ToolCallItem(
                            id=event.tool_call_id,
                            name=event.tool_call_name,
                            parent_message_id=event.parent_message_id,
                            subagent_run_id=event.subagent_run_id,
                        )
                    )
                ]

            case ag.ToolCallArgsEvent():
                return self._append_tool_args(event.tool_call_id, event.delta)

            case ag.ToolCallChunkEvent():
                actions: list[m.UIAction] = []
                tool_id = event.tool_call_id or self._active_tool_id or f"tool-{uuid4().hex[:10]}"
                self._active_tool_id = tool_id
                if tool_id not in self._by_id:
                    actions.append(
                        self._append(
                            m.ToolCallItem(
                                id=tool_id,
                                name=event.tool_call_name or "tool",
                                parent_message_id=event.parent_message_id,
                                subagent_run_id=event.subagent_run_id,
                            )
                        )
                    )
                if event.delta:
                    actions.extend(self._append_tool_args(tool_id, event.delta))
                return actions

            case ag.ToolCallEndEvent():
                item = self._by_id.get(event.tool_call_id)
                if isinstance(item, m.ToolCallItem):
                    item.args_complete = True
                    return [m.UpdateItemAction(item_id=item.id, item=item, render_body=True)]
                return []

            case ag.ToolCallResultEvent():
                return self._apply_tool_result(event)

            # --- Activities, Subagents, Snapshots, Custom events ---
            case ag.ActivitySnapshotEvent():
                return self._handle_activity_snapshot(event)

            case ag.SubagentStartedEvent():
                desc = f": {event.description}" if event.description else ""
                return self.add_notice(f"Subagent started — {event.name}{desc}")

            case ag.SubagentFinishedEvent():
                return self.add_notice(f"Subagent finished ({event.subagent_run_id})")

            case ag.SubagentErrorEvent():
                return self.add_notice(f"Subagent error ({event.subagent_run_id}): {event.message}", level="error")

            case ag.MessagesSnapshotEvent():
                return self._apply_messages_snapshot(event)

            case ag.CustomEvent():
                return self._handle_custom_event(event)

            case _:
                return []

    def _apply_messages_snapshot(self, event: ag.MessagesSnapshotEvent) -> list[m.UIAction]:
        """Replace transcript items with a full AG-UI 1.0 `MessagesSnapshotEvent`."""
        actions = self.clear(keep_pending=False)
        for msg in event.messages:
            if isinstance(msg, ag.UserMessage):
                if isinstance(msg.content, str):
                    if msg.content:
                        actions.extend(self.add_user_prompt(msg.content, item_id=msg.id))
                elif isinstance(msg.content, list):
                    joined_text, att_summaries = m.summarize_input_content(msg.content, estimate_data_size=True)
                    if joined_text or att_summaries:
                        actions.append(
                            self._append(m.UserPromptItem(id=msg.id, text=joined_text, attachments=att_summaries))
                        )
            elif isinstance(msg, ag.AssistantMessage):
                for call in msg.tool_calls or ():
                    actions.append(
                        self._append(
                            m.ToolCallItem(
                                id=call.id,
                                name=call.function.name,
                                args_raw=call.function.arguments,
                                args_complete=True,
                                parent_message_id=msg.id,
                            )
                        )
                    )
                if msg.content:
                    actions.append(self._append(m.AssistantMessageItem(id=msg.id, text=str(msg.content), done=True)))
            elif isinstance(msg, ag.ToolMessage):
                existing = self._by_id.get(msg.tool_call_id)
                if isinstance(existing, m.ToolCallItem):
                    existing.result = str(msg.content)
                    existing.status = "error" if _looks_like_tool_error(existing.result) else "done"
                    actions.append(
                        m.UpdateItemAction(item_id=existing.id, item=existing, done=True, render_body=True)
                    )
            elif getattr(msg, "activity_type", None) == A2UI_ACTIVITY_TYPE and isinstance(
                msg_content := getattr(msg, "content", None), dict
            ):
                actions.extend(self._handle_a2ui_snapshot(msg.id, msg_content, replace=True))
        return actions

    def _append(self, item: m.TranscriptItem) -> m.AppendItemAction:
        self.items.append(item)
        self._by_id[item.id] = item
        return m.AppendItemAction(item=item)

    def _append_text_delta(self, message_id: str, delta: str) -> list[m.UIAction]:
        actions: list[m.UIAction] = []
        item = self._by_id.get(message_id)
        if not isinstance(item, m.AssistantMessageItem):
            item = m.AssistantMessageItem(id=message_id)
            actions.append(self._append(item))
        if delta:
            item.text += delta
            actions.append(m.UpdateItemAction(item_id=item.id, item=item, delta=delta))
        return actions

    def _end_text_message(self, message_id: str) -> list[m.UIAction]:
        if self._active_text_id == message_id:
            self._active_text_id = None
        item = self._by_id.get(message_id)
        if isinstance(item, m.AssistantMessageItem) and not item.done:
            item.done = True
            return [m.UpdateItemAction(item_id=item.id, item=item, done=True)]
        return []

    def _append_reasoning_delta(
        self, message_id: str, delta: str, *, timestamp: int | None
    ) -> list[m.UIAction]:
        actions: list[m.UIAction] = []
        item = self._by_id.get(message_id)
        if not isinstance(item, m.ReasoningItem):
            item = m.ReasoningItem(id=message_id, started_at_ms=timestamp)
            actions.append(self._append(item))
        if delta:
            item.text += delta
            actions.append(m.UpdateItemAction(item_id=item.id, item=item, delta=delta))
        return actions

    def _end_reasoning(self, message_id: str, *, timestamp: int | None) -> list[m.UIAction]:
        if self._active_reasoning_id == message_id:
            self._active_reasoning_id = None
        item = self._by_id.get(message_id)
        if isinstance(item, m.ReasoningItem) and not item.done:
            item.done = True
            if timestamp is not None:
                item.ended_at_ms = timestamp
            return [m.UpdateItemAction(item_id=item.id, item=item, done=True)]
        return []

    def _append_tool_args(self, tool_call_id: str, delta: str) -> list[m.UIAction]:
        actions: list[m.UIAction] = []
        item = self._by_id.get(tool_call_id)
        if not isinstance(item, m.ToolCallItem):
            item = m.ToolCallItem(id=tool_call_id, name="tool")
            actions.append(self._append(item))
        if delta:
            item.args_raw += delta
            # Only update the cheap header preview while args stream; defer syntax highlight until end.
            actions.append(m.UpdateItemAction(item_id=item.id, item=item, delta=delta, render_body=False))
        return actions

    def _apply_tool_result(self, event: ag.ToolCallResultEvent) -> list[m.UIAction]:
        actions: list[m.UIAction] = []
        item = self._by_id.get(event.tool_call_id)
        if not isinstance(item, m.ToolCallItem):
            item = m.ToolCallItem(id=event.tool_call_id, name="tool")
            actions.append(self._append(item))
        item.args_complete = True
        result_text = event.content if isinstance(event.content, str) else str(event.content)
        item.result = result_text
        item.status = "error" if _looks_like_tool_error(result_text) else "done"
        actions.append(m.UpdateItemAction(item_id=item.id, item=item, done=True, render_body=True))
        return actions

    def _handle_run_finished(self, event: ag.RunFinishedEvent) -> list[m.UIAction]:
        self.is_running = False
        self.active_run_id = None
        actions = self._resolve_prompt()

        if event.usage:
            self._accumulate_usage(event.usage)
            actions.append(m.UsageUpdatedAction(usage=self.usage.model_copy()))

        outcome = event.outcome
        if isinstance(outcome, ag.RunFinishedInterruptOutcome) and outcome.interrupts:
            prompts = [
                m.InterruptPrompt(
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
            actions.append(m.InterruptRequestedAction(interrupts=prompts))
        elif isinstance(outcome, ag.RunFinishedCancelledOutcome):
            actions.extend(self.settle_tools("Cancelled by the user"))
            actions.append(
                self._append(m.NoticeItem(id=f"cancel-{uuid4().hex[:10]}", text="Run cancelled", level="warning"))
            )

        actions.append(m.RunStateChangedAction(running=False, run_id=None))
        return actions

    def settle_tools(self, reason: str) -> list[m.UIAction]:
        actions: list[m.UIAction] = []
        for item in self.items:
            if isinstance(item, m.ToolCallItem) and item.status == "running":
                item.status = "error"
                item.args_complete = True
                item.result = reason
                actions.append(m.UpdateItemAction(item_id=item.id, item=item, done=True, render_body=True))
        return actions

    def _accumulate_usage(self, entries: list[Any]) -> None:
        for entry in entries:
            inp = int(getattr(entry, "input_tokens", 0) or 0)
            out = int(getattr(entry, "output_tokens", 0) or 0)
            tot = int(getattr(entry, "total_tokens", 0) or (inp + out))
            self.usage.input_tokens += inp
            self.usage.output_tokens += out
            self.usage.total_tokens += tot
            self.usage.reasoning_tokens += int(getattr(entry, "reasoning_tokens", 0) or 0)
            self.usage.cached_input_tokens += int(getattr(entry, "cached_input_tokens", 0) or 0)
            if inp > 0:
                self.usage.last_input_tokens = inp

    def _handle_activity_snapshot(self, event: ag.ActivitySnapshotEvent) -> list[m.UIAction]:
        activity_type = event.activity_type
        content = event.content if isinstance(event.content, dict) else {"value": event.content}

        if activity_type == "mcp-apps":
            raw_tool_input = content.get("toolInput")
            raw_result = content.get("result")
            item = m.McpAppItem(
                id=event.message_id,
                resource_uri=str(content.get("resourceUri") or content.get("resource_uri") or "ui://app"),
                tool_input=raw_tool_input if isinstance(raw_tool_input, dict) else {},
                result=raw_result if isinstance(raw_result, dict) else {},
                server_id=str(content["serverId"]) if content.get("serverId") else None,
            )
            return self._upsert_item(item, replace=bool(event.replace))

        if activity_type == A2UI_ACTIVITY_TYPE:
            return self._handle_a2ui_snapshot(event.message_id, content, replace=bool(event.replace))

        if activity_type == STATUS_ACTIVITY_TYPE:
            raw_chips_val = content.get("chips")
            raw_chips = raw_chips_val if isinstance(raw_chips_val, list) else []
            chips = tuple(StatusChip.model_validate(c) for c in raw_chips if isinstance(c, dict))
            self.status_chips = chips
            return [m.StatusChipsUpdatedAction(chips=chips)]

        if label := _format_activity_notice(activity_type, content):
            return self.add_notice(label, item_id=f"act-{event.message_id}")
        return []

    def _handle_a2ui_snapshot(
        self, surface_id: str, content: dict[str, Any], *, replace: bool
    ) -> list[m.UIAction]:
        raw_ops = content.get(A2UI_OPERATIONS_KEY)
        ops = [deepcopy(op) for op in raw_ops if isinstance(op, dict)] if isinstance(raw_ops, list) else []
        if not ops:
            return []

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

        if last_delete_idx > last_create_idx:
            if self._by_id.pop(surface_id, None) is not None:
                self.items = [it for it in self.items if it.id != surface_id]
                return [m.RemoveItemAction(item_id=surface_id)]
            return []

        existing = self._by_id.get(surface_id)
        if isinstance(existing, m.A2UISurfaceItem):
            if not replace and last_create_idx < 0:
                existing.operations = [*existing.operations, *ops]
                existing.revision += 1
                return [m.UpdateItemAction(item_id=existing.id, item=existing)]
            if not replace:
                return []
            next_rev = existing.revision + 1
        else:
            next_rev = 1

        item = m.A2UISurfaceItem(id=surface_id, catalog_id=catalog_id, operations=ops, revision=next_rev)
        return self._upsert_item(item, replace=True)

    def _handle_custom_event(self, event: ag.CustomEvent) -> list[m.UIAction]:
        if event.name == CANVAS_COMMIT_EVENT_NAME and isinstance(event.value, dict):
            return self._apply_canvas_commit(event.value)
        if event.name == ASK_USER_EVENT_NAME and isinstance(event.value, dict):
            prompt = m.AskUserPrompt.model_validate(event.value)
            self.pending_ask_user = prompt
            return [m.AskUserRequestedAction(prompt=prompt)]
        if (
            event.name == ASK_USER_RESOLVED_EVENT_NAME
            and isinstance(event.value, dict)
            and self.pending_ask_user
            and event.value.get("request_id") == self.pending_ask_user.request_id
        ):
            return self._resolve_prompt()
        if event.name == NOTICE_EVENT_NAME and isinstance(event.value, dict):
            text = str(event.value.get("text") or "").strip()
            level = str(event.value.get("level") or "info")
            if text:
                return self.add_notice(text, level=level)
        return []

    def _upsert_item(self, item: m.TranscriptItem, *, replace: bool) -> list[m.UIAction]:
        if item.id in self._by_id:
            if not replace:
                return []
            idx = next(i for i, existing in enumerate(self.items) if existing.id == item.id)
            self.items[idx] = item
            self._by_id[item.id] = item
            return [m.UpdateItemAction(item_id=item.id, item=item)]
        return [self._append(item)]


def _parse_surface_action_chip(content: str) -> dict[str, str] | None:
    parsed = parse_surface_action_prompt(content)
    if parsed is None:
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
