"""Per-turn state record and pure helpers used by `ara.core.runtime.turn.TurnRunner`."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from ag_ui.core import (
    BaseEvent,
    ResumeEntry,
    RunAgentInput,
    RunErrorEvent,
    TextMessageChunkEvent,
    TextMessageContentEvent,
    TextMessageStartEvent,
    UserMessage,
)
from pydantic_ai import CancellationToken
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model
from pydantic_ai_harness.permissions import PermissionMode
from pydantic_core import to_json

from ara.core.attachments import UserMessageContent
from ara.core.plugins import PluginGeneration
from ara.core.runtime.agui import _classify_run_error
from ara.core.runtime.types import AgentProfile, InterruptDecision
from ara.core.sessions import RunOutcome
from ara.telemetry import content_enabled, log_event, record_span_error


if TYPE_CHECKING:
    from ara.core.runtime.codriver import CoDriverContext


logger = logging.getLogger("ara.core.session")


@dataclass(eq=False)
class TurnState:
    """Mutable bookkeeping shared by the `TurnRunner` phases of one turn."""

    thread_id: str
    run_id: str
    prompt: UserMessageContent | None
    resume: list[InterruptDecision] | None
    run_input: RunAgentInput | None
    forwarded_props: dict[str, Any] | None
    token: CancellationToken
    queue: asyncio.Queue[BaseEvent | None]
    started_at: float
    agent_name: str
    run_model_label: str
    codriver: CoDriverContext | None = None
    span: Any = None
    timing: Any = None
    output_chunks: list[str] | None = None
    text_roles: dict[str, str] | None = None
    text_role: str = "assistant"
    # Outcome flags observed from the stream (or raised exceptions).
    error: bool = False
    cancelled: bool = False
    interrupted: bool = False
    interrupts: list[Any] = field(default_factory=list)
    # Admission / resolved run options.
    profile: AgentProfile | None = None
    active_gen: PluginGeneration | None = None
    resume_entries: list[ResumeEntry] | None = None
    run_model: Model | None = None
    run_effort: str | None = None
    has_effort_override: bool = False
    run_permission_mode: PermissionMode = "auto"
    explicit_stateless: bool = False
    history_arg: Sequence[ModelMessage] | None = None
    input_msg_id: str | None = None
    # Persistence bookkeeping.
    saved_during_run: bool = False
    # The outcome the turn's own save already recorded, so the common path writes once.
    stamped_outcome: RunOutcome | None = None
    pending_turn_messages: list[ModelMessage] | None = None
    step_run_id: str | None = None
    run_lock_fd: int | None = None


def inject_a2ui_action(effective_input: RunAgentInput) -> RunAgentInput:
    """Append standard AG-UI `forwardedProps.a2uiAction` as a user message for model-authored surfaces.

    Applies identically for empty and populated `messages` (in-process and HTTP callers).
    """
    if not (
        isinstance(effective_input.forwarded_props, dict)
        and isinstance(effective_input.forwarded_props.get("a2uiAction"), dict)
    ):
        return effective_input
    from a2ui.core.schema.v1_0 import A2uiRendererAction, A2uiRendererActionMessage

    raw_a2ui = effective_input.forwarded_props["a2uiAction"]
    if "action" in raw_a2ui and isinstance(raw_a2ui.get("action"), dict):
        validated_msg = A2uiRendererActionMessage.model_validate(raw_a2ui)
        validated_act = validated_msg.action
    elif "userAction" in raw_a2ui and isinstance(raw_a2ui.get("userAction"), dict):
        validated_act = A2uiRendererAction.model_validate(raw_a2ui["userAction"])
        validated_msg = A2uiRendererActionMessage(action=validated_act)
    else:
        validated_act = A2uiRendererAction.model_validate(raw_a2ui)
        validated_msg = A2uiRendererActionMessage(action=validated_act)

    if ":" in validated_act.surface_id:
        raise ValueError(
            "Plugin-owned '<plugin>:<local>' A2UI surfaces must dispatch via POST /a2ui/action."
        )
    summary = (
        (validated_act.user_message or "").strip()
        or f"A2UI action `{validated_act.name}` on surface `{validated_act.surface_id}`"
    )
    action_json = to_json(
        validated_msg.model_dump(mode="json", by_alias=True, exclude_none=True)
    ).decode("utf-8")
    action_user_msg = UserMessage(
        id=f"a2ui-act-{uuid4().hex[:10]}",
        role="user",
        content=f"{summary}\n\n```json\n{action_json}\n```",
    )
    return effective_input.model_copy(update={"messages": [*effective_input.messages, action_user_msg]})


def observe_text(t: TurnState, agui_event: BaseEvent) -> None:
    text_roles = t.text_roles
    assert text_roles is not None
    if isinstance(agui_event, TextMessageStartEvent):
        t.text_role = agui_event.role or "assistant"
        text_roles[agui_event.message_id] = t.text_role
    elif isinstance(agui_event, TextMessageChunkEvent):
        if agui_event.message_id is not None:
            t.text_role = agui_event.role or text_roles.get(agui_event.message_id, "assistant")
            text_roles[agui_event.message_id] = t.text_role
        elif agui_event.role is not None:
            t.text_role = agui_event.role
    if isinstance(agui_event, (TextMessageContentEvent, TextMessageChunkEvent)):
        role = (
            text_roles.get(agui_event.message_id, "assistant")
            if isinstance(agui_event, TextMessageContentEvent)
            else t.text_role
        )
        if (
            agui_event.delta
            and role == "assistant"
            and getattr(agui_event, "subagent_run_id", None) is None
        ):
            if t.timing is not None and t.timing.ttft_ms is None:
                elapsed = t.timing.mark_first_token()
                if t.span is not None:
                    t.span.add_event("first_token", {"ara.elapsed_ms": elapsed})
            if t.output_chunks is not None:
                t.output_chunks.append(agui_event.delta)


def report_run_error(t: TurnState, agui_event: RunErrorEvent) -> None:
    err_type, err_code, http_status = _classify_run_error(agui_event.message, code=agui_event.code)
    record_span_error(t.span, agui_event.message, error_type=err_type or "RunError")
    if content_enabled():
        err_msg = f"Core turn error: {agui_event.message}"
    else:
        meta_parts = [
            part
            for part in (
                err_type,
                f"HTTP {http_status}" if http_status is not None else None,
                f"code={err_code}" if err_code else None,
            )
            if part
        ]
        err_msg = f"Core turn error ({', '.join(meta_parts)})" if meta_parts else "Core turn error"
    log_event(
        logger,
        logging.ERROR,
        err_msg,
        event="turn.error",
        model=t.run_model_label,
        error_type=err_type or "RunError",
        error_code=err_code,
        http_status=http_status,
        outcome="error",
    )
