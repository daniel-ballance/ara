"""AG-UI 1.0 adapter/stream subclasses, cancelled-run history repair, resume entries,
run-error classification, and per-turn telemetry finalization (`_finish_turn`)."""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from typing import Any

from ag_ui.core import (
    ActivityDeltaEvent,
    ActivitySnapshotEvent,
    BaseEvent,
    CustomEvent,
    MessagesSnapshotEvent,
    ResumeEntry,
    RunFinishedEvent,
    RunStartedEvent,
    StateSnapshotEvent,
)
from pydantic_ai.exceptions import RunCancelled
from pydantic_ai.messages import CapabilityEvent, ModelMessage
from pydantic_ai.ui import NativeEvent
from pydantic_ai.ui.ag_ui import AGUIAdapter, AGUIEventStream

from ara.core.runtime.run_activity import run_activity
from ara.core.runtime.types import USER_CANCELLED_TOOL_RETURN_CONTENT, InterruptDecision, monotonic
from ara.perf import Outcome, RuntimePerf, TurnTiming, current_turn
from ara.telemetry import log_event, record_span_cancelled, record_span_ok


logger = logging.getLogger("ara.core.session")


class AraAGUIEventStream(AGUIEventStream[Any, Any]):
    """AG-UI 1.0 event stream forwarding `ara-core` capability events with `to_agui_event()`."""

    async def handle_event(self, event: NativeEvent) -> AsyncIterator[BaseEvent]:
        if notice := run_activity(event):
            yield notice
        async for agui_event in super().handle_event(event):
            yield agui_event

    async def after_stream(self) -> AsyncIterator[BaseEvent]:
        async for event in super().after_stream():
            if isinstance(event, RunFinishedEvent) and event.usage and (turn := current_turn()):
                counts = [u.reasoning_tokens for u in event.usage if u.reasoning_tokens is not None]
                if counts:
                    turn.reasoning_tokens = sum(counts)
            yield event

    async def handle_capability_event(self, event: CapabilityEvent) -> AsyncIterator[BaseEvent]:
        to_agui = getattr(event, "to_agui_event", None)
        if callable(to_agui):
            agui_event = to_agui()
            if isinstance(agui_event, BaseEvent):
                yield agui_event
                return
        async for ev in super().handle_capability_event(event):
            yield ev


class AraAGUIAdapter(AGUIAdapter[Any, Any]):
    """AG-UI 1.0 adapter for `ara-core` supporting live A2UI & status-chip capability events."""

    def build_event_stream(self) -> AGUIEventStream[Any, Any]:
        return AraAGUIEventStream(
            run_input=self.run_input,
            accept=self.accept,
            ag_ui_version=self.ag_ui_version,
            manage_system_prompt=self.manage_system_prompt,
            preserve_file_data=self.preserve_file_data,
            include_usage=self.include_usage,
        )


_HTTP_STATUS_RE = re.compile(
    r"(?i)(?:status[_ ]?code|http(?:/\d(?:\.\d)?)?)\s*[:=]?\s*([45]\d{2})\b"
    r"|\b(400|401|403|404|408|409|413|422|429|500|502|503|504|520|522|524)\b"
)

_ERROR_TYPE_PREFIX_RE = re.compile(r"^\s*([A-Z][A-Za-z0-9_]*(?:Error|Exception|Timeout|Failure))\b")


def _classify_run_error(
    message: str,
    *,
    code: str | None = None,
    exc: BaseException | None = None,
) -> tuple[str | None, str | None, int | None]:
    """Extract non-content diagnostics (`error_type`, `error_code`, `http_status`) for safe logging."""
    error_type: str | None = type(exc).__name__ if exc is not None else None
    if error_type is None and message and (m := _ERROR_TYPE_PREFIX_RE.match(message)):
        error_type = m.group(1)
    error_code = code.strip() if isinstance(code, str) and code.strip() else None
    http_status: int | None = None
    if exc is not None:
        raw_status = getattr(exc, "status_code", None)
        if isinstance(raw_status, int) and 100 <= raw_status <= 599:
            http_status = raw_status
    if http_status is None and message and (m := _HTTP_STATUS_RE.search(message)):
        raw = m.group(1) or m.group(2)
        if raw:
            http_status = int(raw)
    return error_type, error_code, http_status


def cancelled_run_history(run: RunCancelled, *, prompt_id: str | None) -> list[ModelMessage]:
    """Remove the instruction from a cancelled turn that never reached a tool."""

    from pydantic_ai.messages import ModelRequest, ToolCallPart, UserPromptPart

    # SHIM(pydantic-ai): The adapter supplies the UI prompt in message_history,
    # so RunCancelled.new_messages() can omit the prompt actually being cancelled.
    # Remove when: RunCancelled or the UI adapter exposes the submitted request.
    from pydantic_ai.ui._utils import get_ui_message_id

    messages = list(run.all_messages())
    new = run.new_messages()
    if any(isinstance(part, ToolCallPart) for msg in new for part in msg.parts):
        return close_user_cancelled_tool_calls(messages)
    start = len(messages) - len(new)
    for i, msg in enumerate(messages):
        if isinstance(msg, ModelRequest) and (
            i >= start or (prompt_id is not None and get_ui_message_id(msg) == prompt_id)
        ):
            messages[i] = replace(msg, parts=[
                replace(part, content="[Prompt withdrawn by the user]")
                if isinstance(part, UserPromptPart) else part
                for part in msg.parts
            ])
    return close_user_cancelled_tool_calls(messages)


def close_user_cancelled_tool_calls(messages: Sequence[ModelMessage]) -> list[ModelMessage]:
    """Close the tool calls a user cancellation left without results, saying the user cancelled them.

    Pydantic AI closes them at the start of the next run with a neutral "interrupted" result,
    which models read as a failure to retry: QA saw GPT-6 Luna re-run a cancelled
    `sleep 45; echo done` during the next, unrelated turn. Closing them here (with the same
    documented `repair_messages` repair) records why the call has no result, so a cancelled
    destructive command is not silently re-run. Results that already existed are left alone.
    """

    from pydantic_ai.messages import (
        SYNTHESIZED_TOOL_RETURN_METADATA_KEY,
        ModelRequest,
        ToolReturnPart,
        repair_messages,
    )

    original_returns = {
        id(part)
        for msg in messages
        if isinstance(msg, ModelRequest)
        for part in msg.parts
        if isinstance(part, ToolReturnPart)
    }

    def _relabel(part: Any) -> Any:
        if (
            isinstance(part, ToolReturnPart)
            and id(part) not in original_returns
            and (part.metadata or {}).get(SYNTHESIZED_TOOL_RETURN_METADATA_KEY)
        ):
            return replace(part, content=USER_CANCELLED_TOOL_RETURN_CONTENT)
        return part

    return [
        replace(msg, parts=[_relabel(part) for part in msg.parts]) if isinstance(msg, ModelRequest) else msg
        for msg in repair_messages(messages)
    ]


def build_resume_entries(decisions: Sequence[InterruptDecision]) -> list[ResumeEntry]:
    """Build standard AG-UI 1.0 `ResumeEntry` payloads from user interrupt decisions."""
    return [
        ResumeEntry(
            interrupt_id=dec.interrupt_id,
            status="cancelled" if dec.cancelled else "resolved",
            payload=(
                None
                if dec.cancelled
                else {
                    "approved": dec.approved,
                    **({"editedArgs": dec.edited_args} if dec.edited_args is not None else {}),
                    **({"reason": dec.reason} if dec.reason else {}),
                }
            ),
        )
        for dec in decisions
    ]


_TURN_NON_PROGRESS_EVENTS = (
    RunStartedEvent, StateSnapshotEvent, MessagesSnapshotEvent,
    ActivitySnapshotEvent, ActivityDeltaEvent, CustomEvent,
)

_TURN_SPAN_FIELDS = {
    "rss_mb": "process.rss_mb",
    "peak_rss_mb": "process.peak_rss_mb",
    "session_messages_count": "session.messages_count",
    "session_bytes": "session.bytes",
    "session_load_ms": "session.load_ms",
    "session_save_ms": "session.save_ms",
}


def _finish_turn(
    perf: RuntimePerf, timing: TurnTiming | None, span: Any, outcome: Outcome, *,
    started_at: float, run_id: str, model: str,
) -> None:
    if outcome == "ok":
        record_span_ok(span)
    elif outcome == "cancelled":
        record_span_cancelled(span)
    elif span is not None:
        span.set_attribute("ara.outcome", outcome)

    fields: dict[str, Any] = {}
    if timing is not None:
        sample = perf.finish_turn(timing, outcome)
        fields = sample.model_dump(
            exclude={"schema_version", "ended_at", "thread_id", "run_id", "model", "agent", "outcome", "trace_id"},
            exclude_none=True,
        )
        if span is not None:
            span.set_attributes({
                f"ara.{_TURN_SPAN_FIELDS.get(key, key)}": value for key, value in fields.items()
            })
        fields.update(perf_schema_version=sample.schema_version, run_id=run_id, agent=sample.agent)
    else:
        fields["duration_ms"] = int((monotonic() - started_at) * 1000)
    if outcome == "cancelled":
        log_event(logger, logging.INFO, "Core turn cancelled", event="turn.cancelled", model=model, outcome=outcome)
    duration_ms = fields["duration_ms"]
    elapsed = f"{duration_ms / 1000:.1f}s" if duration_ms >= 1000 else f"{int(duration_ms)}ms"
    log_event(
        logger, logging.INFO, f"Core turn finished ({outcome}, {model}, {elapsed})",
        event="turn.finish", model=model, outcome=outcome, **fields,
    )
