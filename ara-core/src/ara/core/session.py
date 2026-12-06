"""Core Ara session runtime (`AraRuntime`) producing AG-UI 1.0 streams.

`AraRuntime` is the heart of `ara-core`: it owns the Pydantic AI `Agent`,
workspace backend, `Permissions`, `AskUser`, `A2UICapability`, hot-reloadable
`PluginRegistry`, conversation history, and `AraAGUIAdapter`.

Interfaces (`ara-tui`, `ara serve` HTTP SSE, or future web UIs) simply consume
the `ag_ui.core.BaseEvent` stream `AraRuntime` yields.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import os
import re
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import ExitStack, aclosing, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

import anyio

from ag_ui.core import (
    ActivityDeltaEvent,
    ActivitySnapshotEvent,
    BaseEvent,
    CustomEvent,
    InputContent,
    MessagesSnapshotEvent,
    ResumeEntry,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    RunStartedEvent,
    StateSnapshotEvent,
    TextMessageStartEvent,
    ToolCallChunkEvent,
    ToolCallStartEvent,
    TextMessageChunkEvent,
    TextMessageContentEvent,
    UserMessage,
)
from pydantic import BaseModel, Field, ValidationError
from pydantic_core import to_json
from pydantic_ai import Agent, CancellationToken, DeferredToolRequests, DeferredToolResults, RunContext, ToolDenied
from pydantic_ai.capabilities import HandleDeferredToolCalls, Hooks
from pydantic_ai.exceptions import RunCancelled
from pydantic_ai.messages import CapabilityEvent, ModelMessage
from pydantic_ai.models import Model, infer_model, infer_model_profile
from pydantic_ai.settings import ModelSettings, ThinkingLevel
from pydantic_ai.ui.ag_ui import AGUIAdapter, AGUIEventStream
from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness.ask_user import (
    AskUser,
    AskUserAnswer,
    AskUserRequest,
    AskUserResponse,
)
from pydantic_ai_harness.permissions import (
    PermissionDecision, PermissionMode, PermissionRequest, Permissions, ask_permissions,
)

from ara.providers import (
    PROVIDER_SETTINGS_FAMILY,
    discover_provider_models,
    format_model_display_name,
    is_ara_model,
    lookup_context_window,
    parse_provider_model,
    resolve_model,
    signed_in_providers,
)
from ara.core.attachments import (
    UserMessageContent,
    agui_content_to_user_content,
    content_has_payload,
    extract_text_from_content,
    materialize_non_native_parts,
)
lazy from a2ui.builder.core.base_node import ComponentBuilderNode
from ara.core.a2ui import (
    A2UI_ACTIVITY_TYPE,
    A2UI_OPERATIONS_KEY,
    STATUS_ACTIVITY_TYPE,
    STATUS_MESSAGE_ID,
    ActionEvent,
    CanvasCapability,
    CanvasReadResult,
    CanvasToolResult,
    StatusChip,
    SurfaceToolResult,
    ThreadSurfaceStore,
    active_surface_store,
    build_create_surface,
    build_delete_surface,
    build_update_components,
    build_update_data_model,
    extract_button_actions,
    scope_component_ids,
    ui,
)
from ara.core.canvas import (
    _UNSET as _CANVAS_UNSET,
    CANVAS_COMMIT_EVENT_NAME,
    A2UIPayload,
    CanvasCommit,
    CanvasError,
    ExtensionBinding,
    RevealHint,
    SurfaceRecord,
    ThreadSurfaceState,
    TileSize,
    TranscriptAnchor,
    collect_component_ids,
)
from ara.core.plugins import (
    CommandSpec,
    Extension,
    Host,
    LifespanHandle,
    LoadedExtension,
    PluginGeneration,
    PluginLoadError,
    PluginRegistry,
    PluginSummary,
    ReloadResult,
    SlashCommand,
    bind_active_hosts,
    reset_active_hosts,
)
from ara.plugin_config import set_plugin_enabled
from ara.trust import is_workspace_trusted, trust_workspace
from ara.core.sessions import (
    RunOutcome,
    SessionStore,
    _validate_session_id,
    sanitize_resumed_messages,
    SessionSummary,
    TurnNode,
    derive_title_from_text,
    export_session_html,
    list_user_turns,
    messages_to_agui_snapshot,
    slice_messages_through_turn,
)
from ara.state_paths import StateLayout, resolve_project_state_layout
from ara.perf import Outcome, RuntimePerf, TurnTiming, should_measure_op
from ara.telemetry import (
    client_perf_enabled,
    content_enabled,
    current_trace_id,
    root_trace_context,
    log_event,
    record_span_cancelled,
    record_span_error,
    record_span_input,
    record_span_ok,
    record_span_output,
    reset_thread_id_context,
    set_thread_id_context,
    start_active_span,
    telemetry_status,
)


def _is_content_enabled() -> bool:
    return content_enabled()
lazy from ara.core.mcp_plugin import (
    AraMCPPlugin,
    MCPServerConfig,
    has_untrusted_project_mcp,
    load_mcp_server_configs,
)

from ara.core.a2ui import (
    JournaledCustomEvent,
)
from ara.core.protocol import (
    ASK_USER_EVENT_NAME,
    ASK_USER_RESOLVED_EVENT_NAME,
    JOURNAL_GAP_EVENT_NAME,
    NOTICE_EVENT_NAME,
    PLUGINS_RELOADED_EVENT_NAME,
    QUEUE_UPDATED_EVENT_NAME,
    RUNTIME_SETTINGS_EVENT_NAME,
    SESSION_DELETED_EVENT_NAME,
    SESSION_UPDATED_EVENT_NAME,
    STEER_DELIVERED_EVENT_NAME,
    THREAD_STATUS_EVENT_NAME,
    USER_SUBMITTED_EVENT_NAME,
    WAKEUP_EVENT_NAME,
    ThreadStatus,
    encode_surface_action_prompt,
)

logger = logging.getLogger("ara.core.session")

# Active live command/action stream: `(thread_id_or_None, queue)`.
_ACTIVE_STREAM_VAR: contextvars.ContextVar[
    tuple[str | None, asyncio.Queue[BaseEvent | None]] | None
] = contextvars.ContextVar("ara_active_stream", default=None)


class QueuedPrompt(BaseModel):
    """One user prompt queued on a busy thread (either mid-run steer or post-turn follow-up)."""

    id: str = Field(default_factory=lambda: f"q-{uuid4().hex[:10]}")
    text: str
    kind: Literal["steer", "followUp"] = "followUp"
    attachments: list[str] = Field(default_factory=list)
    content: list[InputContent] | None = None
    created_at: float = Field(default_factory=time.time)


class JournalRecord(BaseModel):
    """One monotonically sequenced event recorded in `AraRuntime`'s replay journal."""

    seq: int
    thread_id: str
    run_id: str | None = None
    ts: float = Field(default_factory=time.time)
    event: dict[str, Any]


class CompactResult(BaseModel):
    """Summary returned by `AraRuntime.compact_thread` (`/compact`)."""

    thread_id: str
    before_messages: int
    after_messages: int
    before_tokens: int
    after_tokens: int
    compacted: bool


class WorktreeInfo(BaseModel):
    """Git worktree metadata attached to an isolated thread."""

    thread_id: str
    worktree_path: str
    branch: str

REASONING_EFFORT_LEVELS: tuple[str, ...] = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)

REASONING_EFFORT_LABELS: dict[str, str] = {
    "none": "None",
    "minimal": "Minimal",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "Extra",
    "max": "Max",
}


def format_reasoning_effort(effort: str | None) -> str:
    """Format a canonical wire reasoning effort level for display (`None` -> `Default`)."""
    if not effort:
        return "Default"
    return REASONING_EFFORT_LABELS.get(effort, effort.capitalize())


def normalize_reasoning_effort(raw: str | bool | None) -> str | None:
    """Normalize user/API reasoning effort values into canonical wire levels (or `None` for default)."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None if raw else "none"
    cleaned = raw.strip().lower()
    if not cleaned or cleaned in ("default", "auto"):
        return None
    aliases = {
        "off": "none",
        "disabled": "none",
        "extra": "xhigh",
        "extra-high": "xhigh",
        "extra_high": "xhigh",
    }
    normalized = aliases.get(cleaned, cleaned)
    if normalized not in REASONING_EFFORT_LEVELS:
        allowed = ", ".join(REASONING_EFFORT_LEVELS)
        raise ValueError(f"Unsupported reasoning effort {raw!r}; expected one of: default, {allowed}")
    return normalized


class ModelChoice(BaseModel):
    """One selectable model entry surfaced by `/model` and `GET /models`."""

    model_ref: str
    provider: str
    source: str = "subscription"
    context_window: int | None = None
    display_name: str | None = None


_API_KEY_MODEL_SUGGESTIONS: tuple[tuple[str, str], ...] = (
    ("anthropic:claude-opus-5-5", "anthropic"),
    ("anthropic:claude-sonnet-5-5", "anthropic"),
    ("openai:gpt-6.2-sol", "openai"),
    ("openai:gpt-6.2-astra", "openai"),
    ("google:gemini-4-neon", "google"),
)


async def discover_available_models(
    *,
    active_model: str | None = None,
    include_api_suggestions: bool = True,
) -> list[ModelChoice]:
    """Discover selectable models across signed-in subscription providers (+ API-key defaults)."""
    choices: list[ModelChoice] = []
    seen: set[str] = set()

    def _add(ref: str, provider: str, source: str) -> None:
        if not ref or ref in seen:
            return
        seen.add(ref)
        choices.append(
            ModelChoice(
                model_ref=ref,
                provider=provider,
                source=source,
                context_window=_resolve_context_window(None, ref),
            )
        )

    if active_model and ":" in active_model and not active_model.startswith("remote:"):
        prov = active_model.partition(":")[0].partition("@")[0]
        _add(active_model, prov, "active")

    for prefix in signed_in_providers():
        try:
            refs = await discover_provider_models(prefix)
        except Exception:
            refs = []
        for ref in refs:
            _add(ref, prefix, "subscription")

    if include_api_suggestions:
        for ref, prov in _API_KEY_MODEL_SUGGESTIONS:
            _add(ref, prov, "api-key")

    # Populate pretty display names after provider discovery so any
    # provider-supplied catalog labels apply to the active model too.
    for choice in choices:
        choice.display_name = format_model_display_name(choice.model_ref)

    return choices


class InterruptDecision(BaseModel):
    """User's resolution of one AG-UI 1.0 interrupt."""

    interrupt_id: str
    approved: bool
    reason: str | None = None
    edited_args: dict[str, Any] | None = None
    cancelled: bool = False


class AskUserOption(BaseModel):
    """Single option in an `AskUser` question."""

    label: str
    description: str | None = None


class AskUserQuestion(BaseModel):
    """Single multiple-choice question from `AskUser`."""

    header: str
    question: str
    options: list[AskUserOption] = Field(default_factory=list)
    multi_select: bool = False


class AskUserPrompt(BaseModel):
    """Interactive question prompt raised mid-run via `CustomEvent(name='ara.ask_user')`."""

    request_id: str
    approval_tool: str | None = None
    questions: list[AskUserQuestion] = Field(default_factory=list)


class AraAGUIEventStream(AGUIEventStream[Any, Any]):
    """AG-UI 1.0 event stream forwarding `ara-core` capability events with `to_agui_event()`."""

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


USER_CANCELLED_TOOL_RETURN_CONTENT = (
    "Cancelled by the user before it finished; any partial effects may remain. "
    "Do not run this call again unless the user asks for it."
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
    if error_type is None and message:
        if m := _ERROR_TYPE_PREFIX_RE.match(message):
            error_type = m.group(1)
    error_code = code.strip() if isinstance(code, str) and code.strip() else None
    http_status: int | None = None
    if exc is not None:
        raw_status = getattr(exc, "status_code", None)
        if isinstance(raw_status, int) and 100 <= raw_status <= 599:
            http_status = raw_status
    if http_status is None and message:
        if m := _HTTP_STATUS_RE.search(message):
            raw = m.group(1) or m.group(2)
            if raw:
                http_status = int(raw)
    return error_type, error_code, http_status


def cancelled_run_history(run: RunCancelled, *, prompt_id: str | None) -> list[ModelMessage]:
    """Remove the instruction from a cancelled turn that never reached a tool."""
    from dataclasses import replace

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
    from dataclasses import replace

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


class _RuntimeHost:
    """Thread- and worktree-aware `Host` bound to one `(AraRuntime, LoadedExtension)`."""

    def __init__(
        self,
        runtime: AraRuntime,
        loaded: LoadedExtension,
        generation_id: int,
    ) -> None:
        self._runtime = runtime
        self._loaded = loaded
        self._generation_id = generation_id

    @property
    def name(self) -> str:
        return self._loaded.name

    @property
    def project_dir(self) -> Path:
        return self._runtime.workspace_dir

    @property
    def workspace_dir(self) -> Path:
        return self._runtime.workspace_for(self.thread_id)

    @property
    def thread_id(self) -> str | None:
        from ara.telemetry import _THREAD_ID_VAR

        tid = _THREAD_ID_VAR.get()
        if tid:
            return tid
        stream = _ACTIVE_STREAM_VAR.get()
        if stream is not None and stream[0] is not None:
            return stream[0]
        return None

    @property
    def config(self) -> Any:
        return self._loaded.config_value

    @property
    def state(self) -> Any:
        if self._loaded.lifespan is not None:
            return self._loaded.lifespan.state
        return None

    @property
    def can_ask_user(self) -> bool:
        return self._runtime._enable_ask_user

    def _namespaced_surface_id(self, local_id: str) -> str:
        cleaned = local_id.strip()
        if not cleaned or ":" in cleaned:
            raise ValueError(
                f"Extension surface local_id {local_id!r} must be non-empty and must not contain `:`."
            )
        return f"{self._loaded.name}:{cleaned}"

    def _emit_scoped(self, event: BaseEvent, *, thread_id: str | None = None) -> None:
        target_tid = thread_id if thread_id is not None else self.thread_id
        if target_tid is not None:
            self._runtime._record_journal_event(target_tid, event)
        # Keep side-stream events (`_ACTIVE_STREAM_VAR`) unsequenced so an out-of-band
        # command/action HTTP response never advances `ThreadStore.lastAppliedSeq` past
        # in-flight journal SSE events. (`ara.canvas.commit` dedupes by `canvasRev`,
        # and `ara.notice` dedupes by `id`.)
        stream = _ACTIVE_STREAM_VAR.get()
        if stream is not None and (stream[0] is None or target_tid == stream[0]):
            stream[1].put_nowait(event)
            return
        self._runtime.publish_event(event, thread_id=target_tid)

    def _resolve_surface_thread_id(self, thread_id: str | None) -> str:
        target_tid = thread_id if thread_id is not None else self.thread_id
        if target_tid is None:
            target_tid = self._runtime._thread_id
        return target_tid

    def _extension_binding(self) -> ExtensionBinding:
        return ExtensionBinding(
            extension_name=self._loaded.name,
            runtime_id=self._runtime._runtime_id,
            ext_instance_uid=self._loaded.instance_uid,
            generation_id=self._generation_id,
            declared_actions=sorted(self._loaded.extension._actions.keys()),
        )

    async def surface(
        self,
        local_id: str,
        *,
        root: ComponentBuilderNode | None = None,
        components: Sequence[dict[str, Any] | ComponentBuilderNode] | None = None,
        data_model: dict[str, Any] | None = None,
        send_data_model: bool = False,
        title: str | None = None,
        target: Literal["inline", "canvas"] = "inline",
        size: TileSize = "normal",
        page_id: str | None = None,
        page_title: str | None = None,
        replace: bool = True,
        reveal_hint: RevealHint | None = None,
        thread_id: str | None = None,
    ) -> str:
        surface_id = self._namespaced_surface_id(local_id)
        target_tid = self._resolve_surface_thread_id(thread_id)
        seq = self._runtime._next_surface_issue_seq()
        binding = self._extension_binding()
        await self._runtime._commit_extension_render(
            thread_id=target_tid,
            surface_id=surface_id,
            target=target,
            title=title,
            root=root,
            components=components,
            data_model=data_model,
            send_data_model=send_data_model,
            scope_prefix=f"g{self._generation_id}_n{seq}_",
            size=size,
            page_id=page_id,
            page_title=page_title,
            replace=replace,
            reveal_hint=reveal_hint,
            binding=binding,
        )
        return surface_id

    async def update_components(
        self,
        local_id: str,
        *,
        root: ComponentBuilderNode | None = None,
        components: Sequence[dict[str, Any] | ComponentBuilderNode] | None = None,
        title: str | None = None,
        remove_component_ids: Sequence[str] | None = None,
        thread_id: str | None = None,
    ) -> None:
        surface_id = self._namespaced_surface_id(local_id)
        target_tid = self._resolve_surface_thread_id(thread_id)
        binding = self._extension_binding()
        await self._runtime._commit_extension_update(
            thread_id=target_tid,
            surface_id=surface_id,
            extension_name=self._loaded.name,
            title=title,
            root=root,
            components=components,
            remove_component_ids=remove_component_ids,
            binding=binding,
        )

    async def update_data_model(
        self,
        local_id: str,
        *,
        value: Any,
        path: str | None = None,
        thread_id: str | None = None,
    ) -> None:
        surface_id = self._namespaced_surface_id(local_id)
        target_tid = self._resolve_surface_thread_id(thread_id)
        binding = self._extension_binding()
        await self._runtime._commit_extension_update(
            thread_id=target_tid,
            surface_id=surface_id,
            extension_name=self._loaded.name,
            data_model_path=path,
            data_model_value=value,
            binding=binding,
        )

    async def apply_canvas_template(
        self,
        name: str,
        *,
        data: Mapping[str, Any] | None = None,
        mode: Literal["replace", "append", "new_page"] | None = None,
        tile_ids: Sequence[str] | None = None,
        page_id: str | None = None,
        page_title: str | None = None,
        reveal_hint: RevealHint = "auto",
        thread_id: str | None = None,
    ) -> list[str]:
        target_tid = self._resolve_surface_thread_id(thread_id)
        seq = self._runtime._next_surface_issue_seq()
        binding = self._extension_binding()
        records = await self._runtime._commit_extension_apply_template(
            thread_id=target_tid,
            template_name=name,
            data=data,
            mode=mode,
            tile_ids=tile_ids,
            page_id=page_id,
            page_title=page_title,
            scope_prefix=f"g{self._generation_id}_n{seq}_",
            reveal_hint=reveal_hint,
            binding=binding,
        )
        return [rec.surface_id for rec in records]

    async def delete_surface(
        self,
        local_id: str,
        *,
        thread_id: str | None = None,
    ) -> None:
        surface_id = self._namespaced_surface_id(local_id)
        target_tid = self._resolve_surface_thread_id(thread_id)
        await self._runtime._commit_extension_remove(
            thread_id=target_tid,
            surface_id=surface_id,
            binding=self._extension_binding(),
        )

    async def remove_surface(
        self,
        local_id: str,
        *,
        thread_id: str | None = None,
    ) -> None:
        await self.delete_surface(local_id, thread_id=thread_id)

    async def notify(
        self,
        text: str,
        *,
        level: str = "info",
        thread_id: str | None = None,
    ) -> None:
        self._emit_scoped(
            CustomEvent(
                name=NOTICE_EVENT_NAME,
                value={"id": f"notice-{uuid4().hex[:10]}", "text": text, "level": level},
            ),
            thread_id=thread_id,
        )

    async def refresh_status(self) -> None:
        self._runtime.broadcast_event(self._runtime.status_snapshot_event())

    async def ask_user(
        self,
        request: Any,
        *,
        thread_id: str | None = None,
    ) -> AskUserResponse:
        target_tid = thread_id if thread_id is not None else self.thread_id
        return await self._runtime._answer_ask_user(request, thread_id=target_tid)

    async def send_prompt(
        self,
        text: str,
        *,
        thread_id: str | None = None,
    ) -> None:
        target_tid = thread_id if thread_id is not None else self.thread_id
        await self._runtime._dispatch_extension_prompt(text, thread_id=target_tid)

    async def request_reload(self) -> ReloadResult:
        return await self._runtime.request_reload()


def _iter_capabilities_recursive(cap: Any) -> list[Any]:
    """Flatten nested `CombinedCapability` trees so safety checks cannot miss nested `Shell`."""
    if cap is None:
        return []
    nested = getattr(cap, "capabilities", None)
    if isinstance(nested, Sequence):
        out: list[Any] = []
        for child in nested:
            out.extend(_iter_capabilities_recursive(child))
        return out
    return [cap]


def _is_hard_read_only_agent(agent: Agent[Any, Any]) -> bool:
    """Return True when `agent` is a read-only spec (FileSystem(read_only=True) and no Shell)."""
    root_cap = getattr(agent, "root_capability", None)
    has_ro_fs = False
    for cap in _iter_capabilities_recursive(root_cap):
        name = (
            cap.get_serialization_name()
            if callable(getattr(cap, "get_serialization_name", None))
            else None
        ) or type(cap).__name__
        if name == "Shell":
            return False
        if name == "FileSystem":
            if not getattr(cap, "read_only", False):
                return False
            tools = set(getattr(cap, "tools", ()) or ())
            if tools & {"write_file", "edit_file", "create_directory"}:
                return False
            has_ro_fs = True
    return has_ro_fs


def _collect_agent_tool_names(agent: Agent[Any, Any]) -> set[str]:
    """Collect statically declared tool names on `agent` for extension collision validation."""
    names: set[str] = set()
    # SHIM(pydantic-ai): Inspect private `_function_toolset` for static tool-name collision checks.
    # Remove when: `Agent` exposes a public read-only static tool-name or function-toolset property.
    fn_ts = getattr(agent, "_function_toolset", None)
    if fn_ts is not None and isinstance(getattr(fn_ts, "tools", None), dict):
        names.update(fn_ts.tools.keys())
    root_cap = getattr(agent, "root_capability", None)
    for cap in _iter_capabilities_recursive(root_cap):
        raw_tools = getattr(cap, "tools", None)
        if isinstance(raw_tools, Sequence) and not isinstance(raw_tools, (str, bytes)):
            for item in raw_tools:
                if isinstance(item, str):
                    names.add(item)
        try:
            ts = cap.get_toolset()
        except Exception:
            ts = None
        if ts is not None and isinstance(getattr(ts, "tools", None), dict):
            names.update(ts.tools.keys())
    return names


@dataclass(frozen=True, slots=True)
class AgentProfile:
    name: str
    spec_path: Path | None
    agent: Agent[Any, Any]
    is_read_only: bool
    allow_extensions: bool
    base_tool_names: frozenset[str]
    default_model_label: str | None
    default_reasoning_effort: str | None


class _CanvasMCPToolObserver:
    """Thin bridge from `_PersistentMCPToolset` calls to `CanvasToolBindingExecutor`."""

    def __init__(self, executor: Any) -> None:
        self._executor = executor

    async def on_start(self, **kwargs: Any) -> None:
        await self._executor.on_agent_tool_start(**kwargs)

    async def on_finish(self, **kwargs: Any) -> None:
        await self._executor.on_agent_tool_finish(**kwargs)


class AraRuntime:
    """UI-framework-free `ara-core` runtime speaking AG-UI 1.0."""

    def __init__(
        self,
        agent: Agent[Any, Any],
        *,
        model: str | Model | None = None,
        workspace_dir: Path | None = None,
        permission_mode: PermissionMode = "auto",
        plugins: PluginRegistry | None = None,
        mcp_servers: Sequence[MCPServerConfig] | None = None,
        allow_extensions: bool | None = None,
        session_store: SessionStore | None = None,
        enable_persistence: bool = False,
        enable_workspace: bool = True,
        enable_permissions: bool = True,
        enable_ask_user: bool = True,
        ask_user_timeout: float = 300.0,
        enable_a2ui: bool = True,
        thread_id: str | None = None,
        project_mode: Literal["code", "chat"] = "code",
        state_dir: Path | None = None,
        is_chats_worker: bool = False,
        default_agent_spec_path: Path | None = None,
        default_agent_name: str | None = None,

    ) -> None:
        self._agent = agent
        self.workspace_dir = (workspace_dir or Path.cwd()).resolve()
        self.project_mode = "chat" if is_chats_worker else project_mode
        self.is_chats_worker = is_chats_worker
        self.state_layout = (
            StateLayout(state_dir) if state_dir is not None
            else resolve_project_state_layout(self.workspace_dir, chats_worker=is_chats_worker)
        )
        self._step_durability = state_dir is not None or is_chats_worker
        self._profile_model = model
        self._draining = False
        self._profile_cache: OrderedDict[tuple[str, str, int], AgentProfile] = OrderedDict()
        self._permission_mode: PermissionMode = permission_mode
        self._enable_workspace = enable_workspace
        self._enable_permissions = enable_permissions
        self._enable_ask_user = enable_ask_user
        self._ask_user_timeout = ask_user_timeout
        self._enable_a2ui = enable_a2ui
        self._thread_id = thread_id or str(uuid4())
        self.message_history: list[ModelMessage] = []
        self._session_store: SessionStore | None = (
            session_store
            if session_store is not None
            else (SessionStore() if enable_persistence else None)
        )
        self._event_listeners: list[Callable[[BaseEvent], Any]] = []
        self._wakeup_listeners: list[Callable[..., Any]] = []
        self._reload_listeners: list[Callable[[ReloadResult], Any]] = []
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._thread_locks: dict[str, asyncio.Lock] = {}
        self._is_read_only_agent = _is_hard_read_only_agent(agent)
        self._allow_extensions = (
            allow_extensions if allow_extensions is not None else (not self._is_read_only_agent)
        )
        self._base_agent_tool_names = _collect_agent_tool_names(agent)
        self._default_profile = self._make_profile(
            default_agent_name or agent.name or "ara", default_agent_spec_path, agent,
            allow_extensions=self._allow_extensions,
        )
        self._core_extension = self._build_core_extension()
        self._explicit_mcp_servers: list[MCPServerConfig] | None = (
            list(mcp_servers) if mcp_servers is not None else None
        )
        self._owns_registry = plugins is None
        self._reload_lock = asyncio.Lock()
        self._start_lock = asyncio.Lock()
        self._started = False
        self._closed = False
        self._runtime_id = uuid4().hex[:16]
        self._retired_generations: dict[int, PluginGeneration] = {}
        self._inflight_generations: dict[int, PluginGeneration] = {}
        self._inflight_lifecycle_tasks: set[asyncio.Task[Any]] = set()
        self._thread_surfaces: dict[str, ThreadSurfaceState] = {}
        self._surface_locks: dict[str, asyncio.Lock] = {}
        from ara.core.canvas_bindings import (
            CANVAS_ACTIVITY_EVENT_NAME,
            CanvasActivityEvent,
            CanvasToolBindingExecutor,
        )
        from ara.core.canvas_presence import CanvasPresenceStore
        from ara.core.surface_runtime import SurfaceHandlerRunner

        self._surface_handler_runner = SurfaceHandlerRunner()
        self._canvas_presence = CanvasPresenceStore()
        def _publish_canvas_activity(tid: str, act_ev: CanvasActivityEvent) -> None:
            ev = CustomEvent(name=CANVAS_ACTIVITY_EVENT_NAME, value=act_ev.to_wire_value())
            self._record_journal_event(tid, ev)
            self.publish_event(ev, thread_id=tid)

        self._canvas_bindings = CanvasToolBindingExecutor(
            get_surface_lock=self._surface_lock,
            get_surface_state=self.get_surface_state,
            commit_surface_state=self._commit_surface_state,
            publish_activity=_publish_canvas_activity,
            resolve_mcp_tool=self._resolve_mcp_tool_for_canvas,
            invoke_mcp_tool=self._invoke_mcp_tool_for_canvas,
            run_monty_handler=self._surface_handler_runner.execute,
            record_user_event=self._canvas_presence.record_event,
            spawn_bg_task=self._spawn_bg_task,
        )
        self._mcp_tool_observer = _CanvasMCPToolObserver(self._canvas_bindings)
        self._deprecated_inline_replace_warned: set[str] = set()
        self._surface_issue_seq: int = 0
        self._a2ui_stores: dict[str, ThreadSurfaceStore] = {}
        self._extension_help_cap: Any | None = (
            self._build_extension_help_capability()
            if (self._allow_extensions and self._enable_ask_user)
            else None
        )

        if plugins is not None:
            self.plugins = plugins
            # Always ensure core `ara` extension (`/perf`, `/plugins`, `/trust`) is present.
            existing_builtins = list(self.plugins._builtins)
            if not any(b.name == "ara" for b in existing_builtins):
                self.plugins.set_builtins([self._core_extension, *existing_builtins])
        elif not self._allow_extensions:
            # Hard read-only specs (e.g. `review.yaml`) stay strictly isolated from
            # workspace/user/package plugins and MCP servers (even if `mcp_servers=[]`).
            self.plugins = PluginRegistry(
                workspace_dir=self.workspace_dir,
                builtins=[self._core_extension],
                load_entry_points=False,
                allow_project_code=False,
            )
        else:
            builtins = self._build_managed_builtins()
            self.plugins = PluginRegistry.for_workspace(
                self.workspace_dir, builtins=builtins
            )
        self.plugins.reload(base_tool_names=self._base_agent_tool_names)
        self._bind_generation_hosts(self.plugins.current)

        self._model_override: Model | None = None
        self._model_label: str = "default"
        self._context_window: int | None = None
        self._init_model(model)
        self._reasoning_effort: str | None = self._detect_default_reasoning_effort()

        self._perf = RuntimePerf()
        self._thread_lock_users: dict[str, int] = {}
        self._active_tokens: dict[str, CancellationToken] = {}
        self._producer_tasks: set[asyncio.Task[None]] = set()
        self._active_queues: dict[str, asyncio.Queue[BaseEvent | None]] = {}
        self._pending_ask_futures: dict[str, tuple[str | None, asyncio.Future[AskUserResponse]]] = {}
        self._permissions_cap = Permissions(mode=permission_mode) if enable_permissions else None

        # Per-thread canonical server-held history (prevents HTTP prompt-cache busting
        # by preserving provider-native items like encrypted reasoning, tool item IDs,
        # and capability-framed memory snapshots across turns).
        self._thread_histories: dict[str, list[ModelMessage]] = {}
        self._thread_queues: dict[str, list[QueuedPrompt]] = {}
        self._thread_status: dict[str, ThreadStatus] = {}
        self._thread_active_runs: dict[str, str] = {}
        # When each thread's current run began, for clients showing a live "Working 12s" timer.
        self._thread_run_started_at: dict[str, datetime] = {}
        self._client_perf_runs: OrderedDict[str, tuple[str, str | None]] = OrderedDict()
        self._detached_run_responses: dict[str, dict[str, Any]] = {}
        self._thread_live_events: dict[str, list[dict[str, Any]]] = {}
        self._thread_pending_interrupts: dict[str, list[dict[str, Any]]] = {}
        self._thread_interrupt_ended_at: dict[str, tuple[set[str], float]] = {}
        self._thread_pending_ask: dict[str, dict[str, Any]] = {}
        self._thread_worktrees: dict[str, tuple[Path, str]] = {}
        self._detached_run_tasks: dict[str, asyncio.Task[Any]] = {}
        self._model_cache: dict[str, Model] = {}

        # Monotonically sequenced event journal for replay & multiplexed SSE.
        self._journal: deque[JournalRecord] = deque(maxlen=4000)
        self._next_seq: int = 0
        self._journal_subscribers: set[tuple[str | None, asyncio.Queue[JournalRecord]]] = set()

    @property
    def perf(self) -> RuntimePerf:
        return self._perf

    @property
    def runtime_id(self) -> str:
        return self._runtime_id

    @property
    def is_read_only_agent(self) -> bool:
        return self._is_read_only_agent

    @property
    def allow_extensions(self) -> bool:
        return self._allow_extensions

    @property
    def is_draining(self) -> bool:
        return self._draining

    def begin_drain(self) -> None:
        self._draining = True

    def resolve_thread_profile(self, thread_id: str) -> Any:
        return self._resolve_thread_profile(thread_id)

    async def wait_for_detached_runs(self, thread_id: str | None = None) -> None:
        """Await currently active detached run task(s) (used by shutdown and tests)."""
        if thread_id is not None:
            task = self._detached_run_tasks.get(thread_id)
            if task is not None:
                await asyncio.gather(task, return_exceptions=True)
            return
        tasks = list(self._detached_run_tasks.values())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    @property
    def last_seq(self) -> int:
        return self._next_seq

    def _serialize_agui_event(self, event: BaseEvent) -> dict[str, Any]:
        return cast(dict[str, Any], event.model_dump(mode="json", by_alias=True, exclude_none=True))

    def _record_journal_event(
        self,
        thread_id: str,
        event: BaseEvent,
        *,
        run_id: str | None = None,
    ) -> JournalRecord:
        self._next_seq += 1
        payload = self._serialize_agui_event(event)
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
        self._journal.append(rec)
        if thread_id in self._thread_live_events:
            live = self._thread_live_events[thread_id]
            live.append(payload)
            if len(live) > 1200:
                del live[:200]
        for filter_tid, sub_q in list(self._journal_subscribers):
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

    def _set_thread_status(
        self,
        thread_id: str,
        status: ThreadStatus,
        *,
        run_id: str | None = None,
    ) -> None:
        prev = self._thread_status.get(thread_id)
        self._thread_status[thread_id] = status
        if prev != status:
            self._record_journal_event(
                thread_id,
                CustomEvent(
                    name=THREAD_STATUS_EVENT_NAME,
                    value={"threadId": thread_id, "status": status, "runId": run_id},
                ),
                run_id=run_id,
            )

    def thread_status(self, thread_id: str) -> ThreadStatus:
        if prompt := self._thread_pending_ask.get(thread_id):
            return "needs_approval" if prompt.get("approval_tool") else "needs_answer"
        if self._thread_pending_interrupts.get(thread_id):
            return "needs_approval"
        if self._is_thread_running(thread_id):
            return "running"
        stored = self._thread_status.get(thread_id, "idle")
        return "idle" if stored in ("needs_answer", "needs_approval", "running") else stored

    def thread_run_started_at(self) -> dict[str, str]:
        """ISO start time of the run each active thread is executing."""
        return {tid: at.isoformat() for tid, at in self._thread_run_started_at.items()}

    def thread_statuses(self) -> dict[str, ThreadStatus]:
        ids = (
            set(self._thread_status.keys())
            | set(self._active_queues.keys())
            | set(self._thread_pending_interrupts.keys())
            | set(self._thread_pending_ask.keys())
        )
        return {tid: self.thread_status(tid) for tid in ids}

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
        elif after_seq > 0 and self._journal and after_seq < self._journal[0].seq - 1:
            has_gap = True
        records = [
            rec
            for rec in self._journal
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
        self._journal_subscribers.add(entry)
        return entry

    def remove_journal_subscriber(
        self, entry: tuple[str | None, asyncio.Queue[JournalRecord]]
    ) -> None:
        self._journal_subscribers.discard(entry)

    # ── Per-thread prompt queue (steer + followUp) ────────────────────────

    def list_queue(self, thread_id: str) -> list[QueuedPrompt]:
        return list(self._thread_queues.get(thread_id, ()))

    def _emit_queue_updated(self, thread_id: str) -> None:
        ev = CustomEvent(
            name=QUEUE_UPDATED_EVENT_NAME,
            value={
                "threadId": thread_id,
                "queue": [q.model_dump(mode="json") for q in self.list_queue(thread_id)],
            },
        )
        self._record_journal_event(thread_id, ev)
        self.publish_event(ev, thread_id=thread_id)

    def enqueue_prompt(
        self,
        thread_id: str,
        text: str = "",
        *,
        kind: Literal["steer", "followUp"] = "followUp",
        attachments: Sequence[str] | None = None,
        content: Sequence[InputContent] | None = None,
    ) -> QueuedPrompt:
        content_list = list(content) if content is not None else None
        cleaned = text.strip()
        if not cleaned and content_list is not None:
            cleaned = extract_text_from_content(content_list, include_attachment_fallback=True).strip()
        if not cleaned and not content_has_payload(content_list):
            raise ValueError("Queued prompt text cannot be empty.")
        entry = QueuedPrompt(
            text=cleaned,
            kind=kind,
            attachments=list(attachments or ()),
            content=content_list,
        )
        self._thread_queues.setdefault(thread_id, []).append(entry)
        self._emit_queue_updated(thread_id)
        return entry

    def update_queued_prompt(
        self,
        thread_id: str,
        entry_id: str,
        *,
        text: str | None = None,
        kind: Literal["steer", "followUp"] | None = None,
    ) -> QueuedPrompt | None:
        items = self._thread_queues.get(thread_id)
        if not items:
            return None
        for idx, item in enumerate(items):
            if item.id == entry_id:
                updates: dict[str, Any] = {}
                if text is not None:
                    cleaned = text.strip()
                    if not cleaned:
                        raise ValueError("Queued prompt text cannot be empty.")
                    updates["text"] = cleaned
                if kind is not None:
                    updates["kind"] = kind
                updated = item.model_copy(update=updates)
                items[idx] = updated
                self._emit_queue_updated(thread_id)
                return updated
        return None

    def delete_queued_prompt(self, thread_id: str, entry_id: str) -> bool:
        items = self._thread_queues.get(thread_id)
        if not items:
            return False
        before = len(items)
        items[:] = [item for item in items if item.id != entry_id]
        if len(items) != before:
            if not items:
                self._thread_queues.pop(thread_id, None)
            self._emit_queue_updated(thread_id)
            return True
        return False

    def _pop_steer_prompts(self, thread_id: str) -> list[QueuedPrompt]:
        items = self._thread_queues.get(thread_id)
        if not items:
            return []
        steers = [item for item in items if item.kind == "steer"]
        if not steers:
            return []
        remaining = [item for item in items if item.kind != "steer"]
        if remaining:
            self._thread_queues[thread_id] = remaining
        else:
            self._thread_queues.pop(thread_id, None)
        self._emit_queue_updated(thread_id)
        return steers

    def pop_next_queued_prompt(self, thread_id: str) -> QueuedPrompt | None:
        items = self._thread_queues.get(thread_id)
        if not items:
            return None
        entry = items.pop(0)
        if not items:
            self._thread_queues.pop(thread_id, None)
        self._emit_queue_updated(thread_id)
        return entry

    _pop_next_queued_prompt = pop_next_queued_prompt

    def _build_steering_hook(self, thread_id: str) -> Hooks[Any]:
        """Drain `kind='steer'` queued prompts mid-run via `RunContext.enqueue(priority='asap')`."""

        def _drain(ctx: Any) -> None:
            steers = self._pop_steer_prompts(thread_id)
            for item in steers:
                ev_value: dict[str, Any] = {"threadId": thread_id, "id": item.id, "text": item.text}
                if item.content:
                    resolved = materialize_non_native_parts(item.content, thread_id=thread_id)
                    user_items = agui_content_to_user_content(resolved)
                    if user_items:
                        ctx.enqueue(*user_items, priority="asap")
                    else:
                        ctx.enqueue(item.text, priority="asap")
                    if isinstance(resolved, list):
                        ev_value["content"] = [
                            p.model_dump(mode="json", by_alias=True, exclude_none=True)
                            for p in resolved
                        ]
                else:
                    ctx.enqueue(item.text, priority="asap")
                ev = CustomEvent(
                    name=STEER_DELIVERED_EVENT_NAME,
                    value=ev_value,
                )
                self._record_journal_event(thread_id, ev)
                self.publish_event(ev, thread_id=thread_id)

        async def _before_model(ctx: Any, request_context: Any) -> Any:
            _drain(ctx)
            return request_context

        async def _after_tool(
            ctx: Any, *, call: Any, tool_def: Any, args: Any, result: Any
        ) -> Any:
            del call, tool_def, args
            _drain(ctx)
            return result

        return Hooks(
            before_model_request=_before_model,
            after_tool_execute=_after_tool,
            id=f"ara_steering_{thread_id[:8]}",
        )

    def _get_canonical_history(
        self, thread_id: str, *, include_pending_calls: bool = False
    ) -> list[ModelMessage] | None:
        """Load the server-owned canonical `ModelMessage` history for an exact `thread_id`."""
        cached = self._thread_histories.get(thread_id)
        if cached is not None:
            return list(cached)
        store = self._session_store
        if store is None:
            return None
        try:
            path = store._path_for(thread_id)
        except Exception:
            return None
        if not path.is_file():
            return None
        try:
            meta, messages = store.load(thread_id, sanitize=not include_pending_calls)
            if meta.worktree_path and meta.branch and Path(meta.worktree_path).is_dir():
                self._thread_worktrees.setdefault(
                    thread_id, (Path(meta.worktree_path), meta.branch)
                )
            self._thread_histories[thread_id] = list(messages)
            return list(messages)
        except Exception:
            return None

    def _resolve_run_model(self, model_ref: str | None) -> tuple[Model | None, str]:
        if not model_ref or model_ref == self._model_label:
            return self._model_override, self._model_label
        cached = self._model_cache.get(model_ref)
        if cached is None:
            cached = resolve_model(model_ref) if is_ara_model(model_ref) else infer_model(model_ref)
            self._model_cache[model_ref] = cached
        return cached, model_ref

    def _spawn_bg_task(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, context=contextvars.Context())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    @staticmethod
    def _make_profile(name, spec_path, agent, *, allow_extensions=None) -> AgentProfile:
        readonly = _is_hard_read_only_agent(agent)
        model = agent.model
        label = f"{model.system}:{model.model_name}" if isinstance(model, Model) else model
        settings = agent.model_settings or {}
        effort = normalize_reasoning_effort(settings.get("thinking"))
        return AgentProfile(
            name, spec_path, agent, readonly,
            not readonly if allow_extensions is None else allow_extensions,
            frozenset(_collect_agent_tool_names(agent)), label, effort,
        )

    def owned_session(self, thread_id: str, *, exact: bool = True) -> SessionSummary | None:
        _validate_session_id(thread_id)
        store = self._session_store or SessionStore()
        try:
            meta = store.load_meta(thread_id, exact=exact)
        except FileNotFoundError:
            return None
        if meta.workspace_dir != str(self.workspace_dir):
            raise FileNotFoundError("Session not found.")
        return meta

    def context_location(self, thread_id: str | None, *, create: bool = False):
        from ara.core.context_store import resolve_context_location

        return resolve_context_location(
            self.workspace_dir, store=self._session_store or SessionStore(),
            mode=self.project_mode, scratch=self.is_chats_worker, thread_id=thread_id,
            create=create, layout=self.state_layout,
        )

    def workspace_for(self, thread_id: str | None) -> Path:
        """Return the effective workspace for a thread."""
        if thread_id is not None:
            if self.is_chats_worker:
                return self.context_location(thread_id).workspace
            if self.project_mode == "code":
                wt = self._thread_worktrees.get(thread_id)
                if wt is None and self._session_store is not None:
                    meta = self.owned_session(thread_id)
                    if meta and meta.worktree_path and meta.branch:
                        wt = (Path(meta.worktree_path), meta.branch)
                        self._thread_worktrees[thread_id] = wt
                if wt is not None and wt[0].is_dir():
                    return wt[0]
        return self.workspace_dir

    def _state_for(self, thread_id: str) -> StateLayout:
        if self.is_chats_worker:
            return self.context_location(thread_id).layout
        return self.state_layout

    def _resolve_thread_profile(self, thread_id: str, *, requested_agent: str | None = None) -> AgentProfile:
        from ara.packages import discover_agent_specs

        meta = self.owned_session(thread_id) if self.is_chats_worker or requested_agent else None
        if meta is None and self._step_durability and self._session_store is not None:
            try:
                meta = self._session_store.load_meta(thread_id, exact=True)
            except FileNotFoundError:
                pass
        default = self._default_profile
        effective = (
            meta.agent_name if meta and (meta.message_count or not requested_agent)
            else requested_agent or default.name
        )
        workspace = self.workspace_for(thread_id)
        layout = self._state_for(thread_id)
        if requested_agent is not None:
            if not isinstance(requested_agent, str) or not requested_agent:
                raise ValueError("Agent must be a name.")
            choices = discover_agent_specs(None if self.is_chats_worker else self.workspace_dir)
            if requested_agent not in choices:
                raise ValueError(f"Unknown or untrusted agent: {requested_agent}")
        else:
            choices = None
        if effective == default.name and layout == self.state_layout and not requested_agent:
            return default
        choices = choices or discover_agent_specs(None if self.is_chats_worker else self.workspace_dir)
        choice = choices.get(effective)
        if choice is None:
            if requested_agent is not None:
                raise ValueError(f"Unknown or untrusted agent: {effective}")
            # Existing session references a removed or untrusted spec; degrade to the default profile.
            logger.warning("Persisted session %s references unavailable agent %r; falling back to %r", thread_id, effective, default.name)
            return default
        if (
            effective == default.name
            and workspace == self.workspace_dir
            and layout == self.state_layout
            and choice.path == default.spec_path
        ):
            return default
        key = (effective, str(workspace), str(layout.state_dir), choice.path.stat().st_mtime_ns)
        if key in self._profile_cache:
            self._profile_cache.move_to_end(key)
            return self._profile_cache[key]
        from ara.main import load_bound_agent

        agent = load_bound_agent(
            choice.path, workspace_dir=workspace, state_dir=layout.state_dir,
            mode=self.project_mode, model=self._profile_model,
        )
        profile = self._make_profile(effective, choice.path, agent)
        self._profile_cache[key] = profile
        if len(self._profile_cache) > 32:
            self._profile_cache.popitem(last=False)
        return profile

    def _session_run_lock_path(self, thread_id: str) -> Path | None:
        if self._session_store is None:
            return None
        try:
            safe_id = _validate_session_id(thread_id)
        except ValueError:
            return None
        return self._session_store.sessions_dir / f".{safe_id}.run.lock"

    def _try_acquire_session_run_lock(self, thread_id: str) -> int | None:
        """Acquire a non-blocking cross-process advisory lock for an active turn on `thread_id`."""
        path = self._session_run_lock_path(thread_id)
        if path is None:
            return -1
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        if os.name == "posix":
            import fcntl

            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                return None
        return fd

    @staticmethod
    def _release_session_run_lock(fd: int | None) -> None:
        if fd is None or fd < 0:
            return
        try:
            if os.name == "posix":
                import fcntl

                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    async def ensure_thread_reconciled(self, thread_id: str) -> None:
        meta = self.owned_session(thread_id, exact=False)
        if (
            self._session_store is None or meta is None or not meta.active_step_run_id
            or self._is_thread_running(meta.session_id) or meta.session_id in self._detached_run_tasks
        ):
            return
        async with self._lock_for_thread(meta.session_id):
            await self._reconcile_thread_locked(meta.session_id)

    def _new_step_store(self, thread_id: str):
        from pydantic_ai_harness.step_persistence import SqliteStepStore

        layout = self._state_for(thread_id)
        layout.ensure()
        return SqliteStepStore(database=layout.steps_db, max_snapshots_per_run=16)

    async def _reconcile_thread_locked(self, thread_id: str, *, live_failure: bool = False) -> None:
        from pydantic_ai.messages import (
            SYNTHESIZED_TOOL_RETURN_METADATA_KEY, ModelRequest, ToolReturnPart,
        )
        from pydantic_ai_harness.step_persistence.recovery import inspect_recovery

        store = self._session_store
        if store is None:
            return
        try:
            meta = store.load_meta(thread_id, exact=True)
        except FileNotFoundError:
            return
        if (run_id := meta.active_step_run_id) is None:
            return
        if not live_failure and meta.active_step_runtime_id == self._runtime_id and (
            self._is_thread_running(thread_id) or thread_id in self._detached_run_tasks
        ):
            return
        probe_fd: int | None = None
        if not live_failure:
            # Verify across processes (e.g. `ara tui` or `ara run` sharing this session store)
            # that no live owner holds the turn lock before treating `active_step_run_id` as orphaned.
            probe_fd = await asyncio.to_thread(self._try_acquire_session_run_lock, thread_id)
            if probe_fd is None:
                return
        try:
            try:
                meta = store.load_meta(thread_id, exact=True)
            except FileNotFoundError:
                return
            if (run_id := meta.active_step_run_id) is None:
                return
            _, raw = await asyncio.to_thread(store.load, thread_id, sanitize=False)
            try:
                info = await inspect_recovery(store=self._new_step_store(thread_id), run_id=run_id)
            except LookupError:
                # A worker may stop before Harness has registered the run.
                info = None
            unresolved = {effect.tool_call_id for effect in info.unresolved} if info else set()
            messages = sanitize_resumed_messages(info.latest.messages if info and info.latest else raw)
            if unresolved:
                warning = (
                    "Interrupted: worker stopped while this tool call was in flight (side effects unknown). "
                    "Do not re-run automatically without verifying workspace state or asking the user."
                )
                messages = [
                    replace(message, parts=[
                        replace(part, content=warning)
                        if isinstance(part, ToolReturnPart) and part.tool_call_id in unresolved
                        and (part.metadata or {}).get(SYNTHESIZED_TOOL_RETURN_METADATA_KEY) else part
                        for part in message.parts
                    ]) if isinstance(message, ModelRequest) else message
                    for message in messages
                ]
            notice = (
                "The previous run was interrupted. In-flight tools may have changed workspace state."
                if unresolved else "The previous run was interrupted. Its saved progress was recovered."
            )
            if live_failure and not unresolved:
                notice = None
            summary = await asyncio.to_thread(
                store.commit_recovery, thread_id, expected_active_step_run_id=run_id,
                messages=messages, run_outcome="failed", recovery_notice=notice,
            )
            if summary is not None:
                self._thread_histories[thread_id] = messages
                if thread_id == self._thread_id:
                    self.message_history = messages
                self._broadcast_session_updated(summary)
        finally:
            self._release_session_run_lock(probe_fd)

    def _extensions_have_pending_work(self) -> bool:
        gen = self.plugins.current
        if gen.refcount > 0:
            return True
        for loaded in gen.extensions:
            state = loaded.lifespan.value if loaded.lifespan is not None else None
            checker = getattr(state, "has_pending_work", None)
            if callable(checker):
                try:
                    if checker():
                        return True
                except Exception:
                    continue
        return False

    def quiescence_reasons(self) -> list[str]:
        activity = {
            "turns": self._active_queues or self._producer_tasks or self._detached_run_tasks,
            "thread locks": any(lock.locked() for lock in self._thread_locks.values()),
            "prompts": any(self._thread_queues.values()),
            "approvals": self._thread_pending_interrupts,
            "questions": self._pending_ask_futures,
            "lifecycles": self._inflight_lifecycle_tasks,
            "extensions": self._extensions_have_pending_work(),
            "background tasks": self._bg_tasks,
        }
        return [name for name, busy in activity.items() if busy]

    def _next_surface_issue_seq(self) -> int:
        self._surface_issue_seq += 1
        return self._surface_issue_seq

    def _surface_store(
        self, thread_id: str, messages: Sequence[ModelMessage] | None = None
    ) -> ThreadSurfaceStore:
        store = self._a2ui_stores.get(thread_id)
        if store is not None:
            return store
        checkpoint = None
        if self._session_store is not None:
            try:
                checkpoint = self._session_store.load_model_surfaces(thread_id)
                if checkpoint is None and messages is None:
                    messages = self._thread_histories.get(thread_id)
                    if messages is None and self._session_store._path_for(thread_id).is_file():
                        _, messages = self._session_store.load(thread_id, sanitize=False)
            except (OSError, ValueError):
                pass
        store = (
            ThreadSurfaceStore.from_checkpoint(checkpoint)
            if checkpoint is not None
            else ThreadSurfaceStore.from_history(messages or ())
        )
        self._a2ui_stores[thread_id] = store
        return store

    def _snapshot_with_surfaces(
        self, thread_id: str, messages: Sequence[ModelMessage]
    ) -> MessagesSnapshotEvent:
        snapshot = messages_to_agui_snapshot(messages)
        store = self._surface_store(thread_id, messages)
        return snapshot.model_copy(
            update={"messages": [*snapshot.messages, *store.snapshot_activity_messages()]}
        )
    def _build_managed_builtins(self) -> list[Extension[Any]]:
        builtins: list[Extension[Any]] = [self._core_extension]
        if self._explicit_mcp_servers is not None:
            resolved_mcp = list(self._explicit_mcp_servers)
            untrusted = False
        else:
            resolved_mcp = load_mcp_server_configs(self.workspace_dir)
            untrusted = has_untrusted_project_mcp(self.workspace_dir)
        if resolved_mcp or untrusted:
            builtins.append(AraMCPPlugin(resolved_mcp, untrusted_project_file=untrusted))
        return builtins

    def _build_core_extension(self) -> Extension[Any]:
        """Built-in reserved `ara` extension owning `/perf`, `/plugins`, and `/trust`."""
        ext: Extension[Any] = Extension(
            name="ara",
            description="Core Ara management commands (/plugins, /perf, /trust)",
        )

        @ext.command("/perf", "Show recent runtime performance")
        async def _cmd_perf(host: Host[Any], arg: str) -> None:
            await self._perf_command(host, arg)

        async def _render_plugins_card(host: Host[Any]) -> None:
            gen = self.plugins.current
            rows: list[list[str]] = []
            for summary in gen.summaries():
                cmds = ", ".join(summary.commands) or "—"
                rows.append([summary.name, summary.source or "builtin", cmds, summary.description or "—"])

            children: list[ComponentBuilderNode] = [
                ui.Text(text="### Core Extensions"),
            ]
            if rows:
                header = "| Extension | Source | Commands | Description |\n| --- | --- | --- | --- |"
                body_lines = [
                    "| " + " | ".join(cell.replace("|", "\\|").replace("\r", " ").replace("\n", " ") for cell in row) + " |"
                    for row in rows
                ]
                children.append(ui.Text(text="\n".join([header, *body_lines])))
            else:
                children.append(ui.Text(text="No core extensions loaded."))

            if gen.prompts:
                prompt_list = ", ".join(f"`/{n}`" for n in sorted(gen.prompts))
                children.append(ui.Text(text=f"**Prompts:** {prompt_list}", variant="caption"))

            if gen.errors:
                err_lines = "\n".join(f"- `{e.source}`: {e.error}" for e in gen.errors)
                children.append(ui.Text(text=f"> **Load errors**\n>\n{err_lines}"))

            if gen.untrusted_workspace and gen.untrusted_items:
                preview = ", ".join(gen.untrusted_items[:8])
                if len(gen.untrusted_items) > 8:
                    preview += f" (+{len(gen.untrusted_items) - 8} more)"
                children.append(
                    ui.Text(
                        text=(
                            f"> **Untrusted project items gated in `{host.project_dir.name}`:** {preview}. "
                            "Run `/trust` or `ara trust` to approve project plugins, MCP, TUI, and Web code."
                        )
                    )
                )

            buttons: list[ComponentBuilderNode] = [
                ui.Button(
                    child=ui.Text(text="Reload"),
                    variant="primary",
                    action=ui.Action(event=ui.ActionEvent(name="reload", user_message="Reload extensions")),
                )
            ]
            if gen.untrusted_workspace and gen.untrusted_items:
                buttons.append(
                    ui.Button(
                        child=ui.Text(text="Trust workspace"),
                        action=ui.Action(event=ui.ActionEvent(name="trust", user_message="Trust workspace")),
                    )
                )
            for summary in gen.summaries():
                if summary.name in ("ara", "mcp"):
                    continue
                buttons.append(
                    ui.Button(
                        child=ui.Text(text=f"Disable {summary.name}"),
                        action=ui.Action(
                            event=ui.ActionEvent(
                                name="disable",
                                context={"name": summary.name},
                                user_message=f"Disable {summary.name}",
                            )
                        ),
                    )
                )
            children.append(ui.Divider())
            children.append(ui.Row(children=buttons))

            await host.surface(
                "plugins",
                title="Core Extensions",
                root=ui.Card(child=ui.Column(children=children)),
                target="canvas",
                size="wide",
                replace=True,
                reveal_hint="user",
            )

        @ext.command("/plugins", "Inspect and manage loaded extensions, prompts, and trust")
        async def _cmd_plugins(host: Host[Any], arg: str) -> None:
            parts = arg.strip().split()
            if len(parts) >= 2 and parts[0].lower() in ("enable", "disable"):
                target = parts[1]
                enabling = parts[0].lower() == "enable"
                if target == "ara":
                    await host.notify("Cannot disable core extension 'ara'.", level="warning")
                    return
                _written, warn = set_plugin_enabled(
                    target, enabling, project_dir=host.project_dir
                )
                if warn:
                    await host.notify(warn, level="warning")
                await self.request_reload()
                await host.notify(
                    f"{'Enabled' if enabling else 'Disabled'} extension {target!r}.", level="info"
                )
                await _render_plugins_card(host)
                return
            await _render_plugins_card(host)

        @ext.command("/trust", "Approve project-local extensions, MCP, TUI, and Web code for this workspace")
        async def _cmd_trust(host: Host[Any], _arg: str) -> None:
            if not self._allow_extensions:
                await host.notify("Read-only agent cannot load project extensions.", level="warning")
                return
            trust_workspace(host.project_dir)
            await self.request_reload()
            await host.notify(
                f"Trusted workspace {host.project_dir} (plugins, MCP, TUI, Web).", level="info"
            )
            await _render_plugins_card(host)

        @ext.action("reload")
        async def _act_reload(host: Host[Any], _event: ActionEvent) -> None:
            res = await self.request_reload()
            if res.errors:
                await host.notify(
                    f"Reloaded with {len(res.errors)} error(s): {res.errors[0].error}",
                    level="warning",
                )
            else:
                await host.notify(f"Reloaded extensions ({len(res.loaded)} loaded).", level="info")
            await _render_plugins_card(host)

        @ext.action("trust")
        async def _act_trust(host: Host[Any], _event: ActionEvent) -> None:
            await _cmd_trust(host, "")

        @ext.action("disable")
        async def _act_disable(host: Host[Any], event: ActionEvent) -> None:
            target = str(event.context.get("name") or "").strip()
            if not target or target == "ara":
                return
            _written, warn = set_plugin_enabled(target, False, project_dir=host.project_dir)
            if warn:
                await host.notify(warn, level="warning")
            await self.request_reload()
            await host.notify(f"Disabled extension {target!r}.", level="info")
            await _render_plugins_card(host)

        @ext.action("enable")
        async def _act_enable(host: Host[Any], event: ActionEvent) -> None:
            target = str(event.context.get("name") or "").strip()
            if not target:
                return
            _written, warn = set_plugin_enabled(target, True, project_dir=host.project_dir)
            if warn:
                await host.notify(warn, level="warning")
            await self.request_reload()
            await host.notify(f"Enabled extension {target!r}.", level="info")
            await _render_plugins_card(host)

        @ext.command(
            "/canvas",
            "List, open, or save reusable Canvas templates (`/canvas templates`, `/canvas open <name>`, `/canvas save <name>`)",
        )
        async def _cmd_canvas(host: Host[Any], arg: str) -> None:
            import shlex

            try:
                parts = shlex.split(arg.strip())
            except ValueError as exc:
                await host.notify(f"Invalid `/canvas` arguments: {exc}", level="warning")
                return

            tid = host.thread_id or self._thread_id
            if not parts or parts[0].lower() in ("list", "templates", "ls"):
                templates, errors = self.list_canvas_templates()
                if not templates and not errors:
                    await host.notify(
                        "No Canvas templates found in `.ara/canvases/`, `~/.ara/canvases/`, or installed packages. "
                        "Use `/canvas save <name>` to save the current Canvas.",
                        level="info",
                    )
                    return
                lines = [
                    f"- `{t.name}` — {t.title} ({t.tile_count} tile{'s' if t.tile_count != 1 else ''}, {t.source}"
                    + (", ready out-of-box" if t.ready_out_of_box else ", requires inputs")
                    + ")"
                    for t in templates
                ]
                msg = "Canvas templates:\n" + "\n".join(lines)
                if errors:
                    msg += f"\n({len(errors)} invalid template file(s); run `ara pkg check` for details.)"
                await host.notify(msg, level="info")
                return

            sub = parts[0].lower()
            if sub in ("open", "apply", "load") and len(parts) >= 2:
                tpl_name = parts[1]
                mode_arg: Literal["replace", "append", "new_page"] | None = None
                if "--new-page" in parts[2:]:
                    mode_arg = "new_page"
                elif "--append" in parts[2:]:
                    mode_arg = "append"
                elif "--replace" in parts[2:]:
                    mode_arg = "replace"
                try:
                    _commit, created, loaded = await self.apply_canvas_template(
                        tid,
                        name=tpl_name,
                        actor="user",
                        mode=mode_arg,
                        reveal_hint="user",
                    )
                except CanvasError as exc:
                    await host.notify(exc.message, level="warning")
                    return
                await host.notify(
                    f"Opened Canvas template `{loaded.spec.name}` ({len(created)} tile{'s' if len(created) != 1 else ''}).",
                    level="info",
                )
                return

            if sub == "pages":
                state = self.get_surface_state(tid, create_cache=False)
                lines = [
                    f"- `{p.id}` — {p.title} ({len(p.order)} tile{'s' if len(p.order) != 1 else ''})"
                    for p in state.layout.pages
                ]
                await host.notify("Canvas pages:\n" + "\n".join(lines), level="info")
                return

            if sub == "page" and len(parts) >= 2:
                page_op = parts[1].lower()
                try:
                    if page_op in ("new", "add", "create") and len(parts) >= 3:
                        title_str = " ".join(parts[2:])
                        _commit, page = await self.user_create_canvas_page(
                            tid, title=title_str, via_active_stream=True
                        )
                        await host.notify(f"Created Canvas page `{page.id}` ({page.title}).", level="info")
                        return
                    if page_op == "rename" and len(parts) >= 4:
                        pid = parts[2]
                        title_str = " ".join(parts[3:])
                        _commit, page = await self.user_rename_canvas_page(
                            tid, page_id=pid, title=title_str, via_active_stream=True
                        )
                        await host.notify(f"Renamed Canvas page `{page.id}` to {page.title!r}.", level="info")
                        return
                    if page_op in ("rm", "remove", "delete") and len(parts) >= 3:
                        pid = parts[2]
                        await self.user_remove_canvas_page(tid, page_id=pid, via_active_stream=True)
                        await host.notify(f"Removed Canvas page `{pid}`.", level="info")
                        return
                except CanvasError as exc:
                    await host.notify(exc.message, level="warning")
                    return
                await host.notify(
                    "Usage: `/canvas pages` | `/canvas page new <title>` | `/canvas page rename <id> <title>` | `/canvas page rm <id>`",
                    level="info",
                )
                return

            if sub == "save" and len(parts) >= 2:
                tpl_name = parts[1]
                flags = set(parts[2:])
                scope: Literal["workspace", "user"] = "user" if "--user" in flags else "workspace"
                include_data = "--no-data" not in flags
                overwrite = "--overwrite" in flags or "-f" in flags
                try:
                    saved = self.save_canvas_template(
                        tid,
                        name=tpl_name,
                        scope=scope,
                        include_data=include_data,
                        overwrite=overwrite,
                    )
                except CanvasError as exc:
                    await host.notify(exc.message, level="warning")
                    return
                await host.notify(
                    f"Saved Canvas template `{saved['name']}` ({saved['tileCount']} tile(s)) to {saved['path']}.",
                    level="info",
                )
                return

            await host.notify(
                "Usage: `/canvas templates` | `/canvas open <name> [--new-page|--append|--replace]` | "
                "`/canvas save <name> [--user] [--no-data] [--overwrite]` | `/canvas pages` | `/canvas page new <title>`",
                level="info",
            )

        return ext

    def _build_extension_help_capability(self) -> Any:
        """Deferred `ara-extensions` capability (zero turn-0 schema cost) for agent self-extension."""
        from pydantic_ai.capabilities import Capability

        instructions = (
            "Ara Extension Authoring Guide:\n"
            "- Core plugins (UI-free Python): place `.py` files in `.ara/plugins/` (workspace, requires `ara trust`) "
            "or `~/.ara/plugins/` (user). Export `ext = Extension(description=..., config=MyBaseModel)` "
            "(or `create_extension()` or a single `AbstractCapability` subclass).\n"
            "- Decorators on `ext`: `@ext.tool`, `@ext.tool_plain`, `@ext.instructions`, `@ext.hooks.on.<hook>`, "
            "`ext.use(cap_or_factory)`, `@ext.command('/name', 'desc')` `(host, arg)`, "
            "`@ext.action('id')` `(host, event)`, `@ext.status` `(host)` -> `list[StatusChip]`, "
            "`@ext.lifespan` `(host)` async generator.\n"
            "- Inside tools use `host = ext.host(ctx)`. Host provides `project_dir`, `workspace_dir`, "
            "`thread_id`, `config`, `state`, `surface(local_id, root=ui.Card(child=ui.Column(children=[...])), data_model=..., "
            "title=..., target='inline'|'canvas', size='compact'|'normal'|'wide', reveal_hint=...)`, "
            "`update_components(...)`, `update_data_model(...)`, `delete_surface(...)`, "
            "`notify(...)`, `refresh_status()`, `ask_user(...)`, `send_prompt(...)`, `request_reload()`.\n"
            "- Unified themes: place a single `.toml` file in `.ara/themes/<slug>.toml` (workspace) or `~/.ara/themes/<slug>.toml` (user); "
            "built-ins `ara`, `t3-slate`, `omarchy`, `paper` are reserved and all color values must be `#RGB`, `#RRGGBB`, or `#RRGGBBAA`.\n"
            "  Prefer defining BOTH `[dark]` and `[light]` palette tables in the same `.toml` file so one theme adapts cleanly to System/Light/Dark "
            "(do NOT split light and dark into two separate `.toml` files). Allowed palette keys inside `[dark]` / `[light]`: "
            "`background`, `surface`, `panel`, `foreground`, `primary`, `secondary`, `accent`, `accent_ink`, `success`, `warning`, `error`, `code_bg` "
            "(top-level metadata: `name`, `label`). Single-mode themes (`[dark]` alone, `[light]` alone, or flat keys with `dark = true|false`) also work.\n"
            "- TUI customizations: `.ara/tui/*.{py,tcss}` (`A2UI_COMPONENTS`, `THEMES`, `CSS`, `KEYBINDINGS`, `setup(app)`).\n"
            "- Web customizations: `.ara/web/*.{css,js,mjs}` (`export function activate(api) { ... }` with `registerComponent`, `registerCommand`, `onEvent`, `runCommand`, `sendPrompt`, `toast`).\n"
            "- Packages & validation via shell: `ara pkg check [path] --json`, `ara pkg list --json`, "
            "`ara pkg install <spec> [-e]`, `ara pkg enable|disable <name> [--workspace]`, `ara trust`.\n"
            "- After writing or editing an extension, run `ara pkg check --json` to verify syntax and tool collisions, "
            "then call `reload_extensions()` to activate changes."
        )

        async def reload_extensions() -> dict[str, Any]:
            """Hot-reload Ara core extensions, prompts, themes, and web/TUI assets."""
            res = await self.request_reload()
            return res.model_dump(mode="json")

        return Capability(
            id="ara-extensions",
            description="Author, validate, and hot-reload Ara extensions, themes, and interface customizations.",
            instructions=instructions,
            tools=[reload_extensions],
            defer_loading=True,
        )

    def _bind_generation_hosts(
        self, generation: PluginGeneration, *, update_existing: bool = False
    ) -> None:
        """Bind `_RuntimeHost` instances to newly admitted extensions.

        Reused extensions keep their prior `_generation_id` until commit
        (`update_existing=True`) so a losing concurrent reload never corrupts
        the active generation's surface ownership.
        """
        for loaded in generation.extensions:
            if loaded.host is None:
                loaded.host = _RuntimeHost(self, loaded, generation.generation_id)
            elif update_existing:
                loaded.host._generation_id = generation.generation_id
            if loaded.name == "mcp" and loaded.host.state is not None:
                loaded.host.state.tool_call_observer = self._mcp_tool_observer

    def _active_mcp_state(self) -> Any | None:
        for loaded in self.plugins.current.extensions:
            if loaded.name == "mcp" and loaded.host is not None and loaded.host.state is not None:
                return loaded.host.state
        return None

    async def _resolve_mcp_tool_for_canvas(self, tool_spec: str) -> Any | None:
        await self.start()
        mcp_state = self._active_mcp_state()
        if mcp_state is None:
            return None
        resolved = await mcp_state.resolve_tool(tool_spec)
        return resolved[3] if resolved is not None else None

    async def _invoke_mcp_tool_for_canvas(
        self, tool_spec: str, args: dict[str, Any], thread_id: str
    ) -> Any:
        await self.start()
        mcp_state = self._active_mcp_state()
        if mcp_state is None:
            raise LookupError("MCP extension is not active.")
        return await mcp_state.invoke_tool_direct(tool_spec, args, thread_id=thread_id)

    def update_canvas_presence(
        self,
        thread_id: str,
        *,
        active_page_id: str | None = None,
        focused_instance_id: str | None = None,
    ) -> dict[str, Any]:
        """Record ephemeral client Canvas viewport state (active page & focused tile)."""
        focused_sid: str | None = None
        if focused_instance_id:
            rec = self.get_surface_state(thread_id, create_cache=False).get_active(focused_instance_id)
            if rec is not None:
                focused_sid = rec.surface_id
        presence = self._canvas_presence.update_presence(
            thread_id,
            active_page_id=active_page_id,
            focused_instance_id=focused_instance_id,
            focused_surface_id=focused_sid,
        )
        return presence.model_dump(mode="json", by_alias=True, exclude_none=True)

    async def user_patch_surface_data(
        self,
        thread_id: str,
        instance_id: str,
        *,
        patch: Mapping[str, Any],
    ) -> tuple[CanvasCommit, SurfaceRecord]:
        """Commit a path-level user draft `dataModel` patch onto a live Canvas tile."""
        from ara.core.canvas_presence import format_patch_summary

        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id)
            next_state, commit, rec, _changed = state.patch_surface_data(
                surface_ref=instance_id,
                patch=patch,
                actor="user",
            )
            await self._commit_surface_state(
                thread_id, next_state, commit, via_active_stream=False
            )
            self._canvas_presence.record_event(
                thread_id, "draft", format_patch_summary(rec.surface_id, patch)
            )
            return commit, rec

    def _referenced_extension_ids(self, *, exclude_gen_id: int | None = None) -> set[int]:
        """Return object ids of extensions still referenced by any live, retired, or in-flight generation.

        Must be called while holding `self._reload_lock`.
        """
        ids: set[int] = set()
        if self.plugins.current.generation_id != exclude_gen_id:
            ids.update(id(ext) for ext in self.plugins.current.extensions)
        for gid, gen in self._retired_generations.items():
            if gid != exclude_gen_id:
                ids.update(id(ext) for ext in gen.extensions)
        for gid, gen in self._inflight_generations.items():
            if gid != exclude_gen_id:
                ids.update(id(ext) for ext in gen.extensions)
        return ids

    async def _stop_extensions(self, extensions: Sequence[LoadedExtension]) -> None:
        """Stop lifespans on `extensions`, shielding cleanup from repeated cancellation."""
        cancelled = False
        for loaded in extensions:
            handle = loaded.lifespan
            loaded.lifespan = None
            loaded.started = False
            if handle is None:
                continue
            while True:
                try:
                    await handle.stop()
                    break
                except asyncio.CancelledError:
                    cancelled = True
                except Exception:
                    break
        if cancelled:
            raise asyncio.CancelledError

    async def _start_generation(
        self, generation: PluginGeneration
    ) -> tuple[PluginGeneration, list[PluginLoadError]]:
        """Start lifespans and resolve `ext.use(factory)` for not-yet-started extensions."""
        self._bind_generation_hosts(generation, update_existing=False)
        start_errors: list[PluginLoadError] = []
        surviving: list[LoadedExtension] = []
        newly_started: list[LoadedExtension] = []

        for loaded in generation.extensions:
            if self._closed:
                break
            if loaded.started:
                surviving.append(loaded)
                continue
            try:
                if loaded.extension._lifespan_factory is not None:
                    handle = LifespanHandle(
                        loaded.name,
                        loaded.extension._lifespan_factory,
                        loaded.host,
                    )
                    loaded.lifespan = handle
                    await handle.start()
                resolved_uses: list[Any] = []
                for item in loaded.extension._uses:
                    cap = item(loaded.host) if callable(item) else item
                    if cap is not None:
                        resolved_uses.append(cap)
                loaded.resolved_uses = resolved_uses
                loaded.started = True
                newly_started.append(loaded)
                surviving.append(loaded)
            except asyncio.CancelledError:
                to_clean = [*newly_started]
                if loaded not in to_clean:
                    to_clean.append(loaded)
                try:
                    await self._stop_extensions(to_clean)
                except asyncio.CancelledError:
                    pass
                raise
            except BaseException as exc:
                if isinstance(exc, KeyboardInterrupt):
                    raise
                if loaded.lifespan is not None:
                    try:
                        await loaded.lifespan.stop()
                    except Exception:
                        pass
                    loaded.lifespan = None
                loaded.started = False
                start_errors.append(
                    PluginLoadError(
                        source=loaded.source_label,
                        error=f"Lifespan/startup failed: {type(exc).__name__}: {exc}",
                    )
                )

        if not start_errors:
            return generation, []
        cleaned = PluginGeneration(
            generation_id=generation.generation_id,
            extensions=tuple(surviving),
            prompts=dict(generation.prompts),
            errors=(*generation.errors, *start_errors),
            untrusted_workspace=generation.untrusted_workspace,
            untrusted_items=generation.untrusted_items,
        )
        return cleaned, start_errors

    def _schedule_generation_retire(self, old_gen: PluginGeneration) -> None:
        """Retire `old_gen` once drained, stopping only extensions unreferenced everywhere."""
        old_gen.mark_retired()
        self._retired_generations[old_gen.generation_id] = old_gen

        async def _retire() -> None:
            try:
                await old_gen.wait_drained()
                async with self._reload_lock:
                    self._retired_generations.pop(old_gen.generation_id, None)
                    keep_ids = self._referenced_extension_ids()
                    to_stop = [ext for ext in old_gen.extensions if id(ext) not in keep_ids]
                if to_stop:
                    await self._stop_extensions(to_stop)
            except asyncio.CancelledError:
                # `aclose()` cancels background retire tasks and then sweeps all remaining lifespans.
                raise
            finally:
                self._retired_generations.pop(old_gen.generation_id, None)

        self._spawn_bg_task(_retire())

    # ── Dynamic Canvas State, Persistence & Commits ──────────────────────────

    def _surface_lock(self, thread_id: str) -> asyncio.Lock:
        lock = self._surface_locks.get(thread_id)
        if lock is None:
            lock = asyncio.Lock()
            self._surface_locks[thread_id] = lock
        return lock

    def get_surface_state(self, thread_id: str, *, create_cache: bool = True) -> ThreadSurfaceState:
        """Return cached (or lazily loaded) `ThreadSurfaceState` for `thread_id`."""
        state = self._thread_surfaces.get(thread_id)
        if state is not None:
            return state
        if self._session_store is not None:
            loaded = self._session_store.load_surfaces(thread_id)
            loaded = loaded.mark_foreign_extensions_stale(self._runtime_id)
        else:
            loaded = ThreadSurfaceState(thread_id=thread_id)
        if create_cache or loaded.surfaces or loaded.canvas_rev > 0:
            self._thread_surfaces[thread_id] = loaded
        return loaded

    def _persist_surfaces(self, state: ThreadSurfaceState) -> bool:
        if self._session_store is not None:
            try:
                return self._session_store.save_surfaces(state) is not False
            except Exception:
                logger.warning("Failed to persist surfaces sidecar for %s", state.thread_id, exc_info=True)
        return True

    async def _commit_surface_state(
        self,
        thread_id: str,
        state: ThreadSurfaceState,
        *commits: CanvasCommit | None,
        via_active_stream: bool = True,
        publish_live: bool = True,
    ) -> CustomEvent | None:
        """Join the durable write and publish under the caller's per-thread lock."""
        previous = self._thread_surfaces.get(thread_id)
        cancelled: asyncio.CancelledError | None = None
        write = asyncio.create_task(asyncio.to_thread(self._persist_surfaces, state))
        with anyio.CancelScope(shield=True):
            while not write.done():
                try:
                    await asyncio.shield(write)
                except asyncio.CancelledError as exc:
                    cancelled = exc
        # Synchronous session deletion may have invalidated this transaction.
        event = None
        if write.result() and self._thread_surfaces.get(thread_id) is previous:
            self._thread_surfaces[thread_id] = state
            for commit in commits:
                if commit is not None:
                    event = self._emit_canvas_commit(
                        thread_id, commit, via_active_stream=via_active_stream and cancelled is None,
                        publish_live=publish_live or cancelled is not None,
                    )
        if cancelled is not None:
            raise cancelled
        return event

    def _emit_canvas_commit(
        self,
        thread_id: str,
        commit: CanvasCommit,
        *,
        via_active_stream: bool = True,
        publish_live: bool = True,
    ) -> CustomEvent:
        ev = CustomEvent(name=CANVAS_COMMIT_EVENT_NAME, value=commit.to_wire_value())
        self._record_journal_event(thread_id, ev)
        if not publish_live:
            return ev
        stream = _ACTIVE_STREAM_VAR.get() if via_active_stream else None
        if stream is not None and (stream[0] is None or thread_id == stream[0]):
            # Side streams stay unsequenced so they never skip in-flight journal SSE events.
            stream[1].put_nowait(ev)
        else:
            self.publish_event(ev, thread_id=thread_id)
        return ev

    def _is_active_extension_uid(self, ext_uid: str) -> bool:
        return not self._closed and any(ext.instance_uid == ext_uid for ext in self.plugins.current.extensions)

    async def _commit_extension_render(
        self,
        *,
        thread_id: str,
        surface_id: str,
        target: Literal["inline", "canvas"],
        title: str | None,
        root: Any | None = None,
        components: Sequence[Any] | None = None,
        data_model: dict[str, Any] | None = None,
        send_data_model: bool = False,
        scope_prefix: str | None = None,
        size: TileSize,
        page_id: str | None = None,
        page_title: str | None = None,
        replace: bool,
        reveal_hint: RevealHint | None,
        binding: ExtensionBinding,
    ) -> SurfaceRecord:
        if not self._is_active_extension_uid(binding.ext_instance_uid):
            raise CanvasError(
                "retired_extension",
                f"Retired extension instance {binding.extension_name!r} cannot modify surfaces.",
            )
        async with self._surface_lock(thread_id):
            if not self._is_active_extension_uid(binding.ext_instance_uid):
                raise CanvasError(
                    "retired_extension",
                    f"Retired extension instance {binding.extension_name!r} cannot modify surfaces.",
                )
            state = self.get_surface_state(thread_id)
            anchor: TranscriptAnchor | None = None
            if target == "inline":
                turn_idx = len(list_user_turns(self._get_canonical_history(thread_id) or ()))
                anchor = TranscriptAnchor(turn_index=turn_idx)
            # Re-stamp generation_id from current generation to stay linearized with reloads.
            live_binding = binding.model_copy(update={"generation_id": self.plugins.current.generation_id})
            next_state, commit, rec, auto_promoted = state.render_surface(
                surface_id=surface_id,
                target=target,
                owner_kind="extension",
                actor="extension",
                title=title,
                root=root,
                components=components,
                data_model=data_model,
                send_data_model=send_data_model,
                scope_prefix=scope_prefix,
                size=size,
                page_id=page_id,
                page_title=page_title,
                anchor=anchor,
                extension_binding=live_binding,
                replace=replace,
                reveal_hint=reveal_hint,
            )
            if auto_promoted and surface_id not in self._deprecated_inline_replace_warned:
                self._deprecated_inline_replace_warned.add(surface_id)
                logger.warning(
                    "Extension surface %r called replace=True on an inline card; "
                    "auto-promoted to Canvas. Pass target='canvas' explicitly.",
                    surface_id,
                )
            if commit is not None:
                await self._commit_surface_state(thread_id, next_state, commit)
            return rec

    async def _commit_extension_update(
        self,
        *,
        thread_id: str,
        surface_id: str,
        extension_name: str,
        title: str | None = None,
        root: Any | None = None,
        components: Sequence[Any] | None = None,
        remove_component_ids: Sequence[str] | None = None,
        data_model: dict[str, Any] | None = None,
        data_model_path: str | None = None,
        data_model_value: Any = _CANVAS_UNSET,
        binding: ExtensionBinding | None = None,
    ) -> SurfaceRecord:
        if binding is not None and not self._is_active_extension_uid(binding.ext_instance_uid):
            raise CanvasError(
                "retired_extension",
                f"Retired extension instance {extension_name!r} cannot update surfaces.",
            )
        async with self._surface_lock(thread_id):
            if binding is not None and not self._is_active_extension_uid(binding.ext_instance_uid):
                raise CanvasError(
                    "retired_extension",
                    f"Retired extension instance {extension_name!r} cannot update surfaces.",
                )
            state = self.get_surface_state(thread_id)
            cur = state.get_active(surface_id)
            prom_commit = None
            # Auto-promote legacy inline extension surfaces to Canvas before updating.
            if cur is not None and cur.placement == "inline":
                state, prom_commit, _rec, _already = state.promote_surface(
                    surface_ref=surface_id,
                    actor="extension",
                    extension_name=extension_name,
                    reveal_hint="auto",
                )
            live_binding = (
                binding.model_copy(update={"generation_id": self.plugins.current.generation_id})
                if binding is not None
                else None
            )
            next_state, commit, rec = state.update_surface(
                surface_ref=surface_id,
                actor="extension",
                extension_name=extension_name,
                title=title,
                root=root,
                components=components,
                remove_component_ids=remove_component_ids,
                data_model=data_model,
                data_model_path=data_model_path,
                data_model_value=data_model_value,
                extension_binding=live_binding,
                scope_prefix=(
                    f"g{live_binding.generation_id}_n{self._next_surface_issue_seq()}_"
                    if root is not None and live_binding is not None else None
                ),
            )
            await self._commit_surface_state(thread_id, next_state, prom_commit, commit)
            return rec

    async def _commit_extension_remove(
        self,
        *,
        thread_id: str,
        surface_id: str,
        binding: ExtensionBinding,
    ) -> None:
        def require_active() -> None:
            if not self._is_active_extension_uid(binding.ext_instance_uid):
                raise CanvasError("retired_extension", f"Retired extension {binding.extension_name!r} cannot delete surfaces.")

        require_active()
        async with self._surface_lock(thread_id):
            require_active()
            state = self.get_surface_state(thread_id)
            next_state, commit, _rec, _undo = state.remove_surface(
                surface_ref=surface_id,
                actor="extension",
                extension_name=binding.extension_name,
            )
            if next_state is not state:
                await self._commit_surface_state(thread_id, next_state, commit)

    async def _reconcile_surfaces_after_reload(self) -> None:
        """Linearized per-thread reconciliation against the live `plugins.current` generation."""
        for tid in list(self._thread_surfaces):
            async with self._surface_lock(tid):
                if self._closed:
                    return
                state = self._thread_surfaces.get(tid)
                if state is None:
                    continue
                cur_gen = self.plugins.current
                active_ext_uids = {ext.instance_uid for ext in cur_gen.extensions}
                next_state, commit = state.reconcile_reload(
                    active_ext_uids=active_ext_uids,
                    new_generation_id=cur_gen.generation_id,
                )
                if next_state is not state:
                    await self._commit_surface_state(tid, next_state, commit, via_active_stream=False)

    async def user_promote_surface(
        self,
        thread_id: str,
        instance_id: str,
        *,
        expected_layout_rev: int | None = None,
        size: TileSize | None = None,
        page_id: str | None = None,
        page_title: str | None = None,
    ) -> tuple[CanvasCommit | None, SurfaceRecord]:
        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id)
            if expected_layout_rev is not None and state.layout.layout_rev != expected_layout_rev:
                raise CanvasError(
                    "stale_revision",
                    f"Canvas layout_rev is {state.layout.layout_rev}, expected {expected_layout_rev}.",
                    details={"current_layout_rev": state.layout.layout_rev},
                )
            next_state, commit, rec, _already = state.promote_surface(
                surface_ref=instance_id,
                actor="user",
                size=size,
                page_id=page_id,
                page_title=page_title,
                reveal_hint="user",
            )
            if next_state is not state:
                await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
            return commit, rec

    async def user_arrange_canvas(
        self,
        thread_id: str,
        *,
        expected_layout_rev: int | None = None,
        order: Sequence[str] | None = None,
        sizes: dict[str, TileSize] | None = None,
        page_id: str | None = None,
        move_tiles: dict[str, str] | None = None,
    ) -> CanvasCommit | None:
        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id, create_cache=False)
            if not state.layout.order:
                raise CanvasError("not_found", "This thread has no Canvas tiles.")
            next_state, commit = state.arrange_canvas(
                actor="user",
                expected_layout_rev=expected_layout_rev,
                order=order,
                sizes=sizes,
                page_id=page_id,
                move_tiles=move_tiles,
            )
            if next_state is not state:
                await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
            return commit

    async def user_create_canvas_page(
        self,
        thread_id: str,
        *,
        title: str,
        page_id: str | None = None,
        after_page_id: str | None = None,
        via_active_stream: bool = False,
    ) -> tuple[CanvasCommit, Any]:
        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id)
            next_state, commit, page = state.create_page(
                title=title,
                page_id=page_id,
                after_page_id=after_page_id,
                actor="user",
            )
            await self._commit_surface_state(
                thread_id, next_state, commit, via_active_stream=via_active_stream
            )
            return commit, page

    async def user_rename_canvas_page(
        self,
        thread_id: str,
        *,
        page_id: str,
        title: str,
        via_active_stream: bool = False,
    ) -> tuple[CanvasCommit | None, Any]:
        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id)
            next_state, commit, page = state.rename_page(
                page_id=page_id,
                title=title,
                actor="user",
            )
            if next_state is not state:
                await self._commit_surface_state(
                    thread_id, next_state, commit, via_active_stream=via_active_stream
                )
            return commit, page

    async def user_reorder_canvas_pages(
        self,
        thread_id: str,
        *,
        page_order: Sequence[str],
        expected_layout_rev: int | None = None,
        via_active_stream: bool = False,
    ) -> CanvasCommit | None:
        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id)
            next_state, commit = state.reorder_pages(
                page_order=page_order,
                expected_layout_rev=expected_layout_rev,
                actor="user",
            )
            if next_state is not state:
                await self._commit_surface_state(
                    thread_id, next_state, commit, via_active_stream=via_active_stream
                )
            return commit

    async def user_remove_canvas_page(
        self,
        thread_id: str,
        *,
        page_id: str,
        move_tiles_to: str | None = None,
        via_active_stream: bool = False,
    ) -> CanvasCommit:
        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id)
            next_state, commit = state.remove_page(
                page_id=page_id,
                move_tiles_to=move_tiles_to,
                actor="user",
            )
            await self._commit_surface_state(
                thread_id, next_state, commit, via_active_stream=via_active_stream
            )
            return commit

    async def user_move_tile_to_page(
        self,
        thread_id: str,
        *,
        surface_ref: str,
        target_page_id: str,
        target_page_title: str | None = None,
        via_active_stream: bool = False,
    ) -> tuple[CanvasCommit | None, SurfaceRecord]:
        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id)
            next_state, commit, rec = state.move_tile_to_page(
                surface_ref=surface_ref,
                target_page_id=target_page_id,
                target_page_title=target_page_title,
                actor="user",
            )
            if next_state is not state:
                await self._commit_surface_state(
                    thread_id, next_state, commit, via_active_stream=via_active_stream
                )
            return commit, rec

    async def user_reset_layout(self, thread_id: str) -> CanvasCommit:
        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id, create_cache=False)
            if not state.layout.order:
                raise CanvasError("not_found", "This thread has no Canvas tiles.")
            next_state, commit = state.reset_layout(actor="user")
            if next_state is not state:
                await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
            return commit

    async def user_dismiss_surface(
        self,
        thread_id: str,
        instance_id: str,
    ) -> tuple[CanvasCommit | None, str | None]:
        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id)
            next_state, commit, _rec, undo_token = state.remove_surface(
                surface_ref=instance_id,
                actor="user",
            )
            if next_state is not state:
                await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
            return commit, undo_token

    async def user_restore_surface(
        self,
        thread_id: str,
        instance_id: str,
        undo_token: str,
    ) -> tuple[CanvasCommit, SurfaceRecord]:
        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id)
            next_state, commit, rec = state.restore_surface(
                instance_id=instance_id,
                undo_token=undo_token,
            )
            if next_state is not state:
                await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
            return commit, rec

    # ── Canvas Templates (Discovery, Apply, Export/Save) ─────────────────────

    def _template_workspace_dir(self) -> Path:
        return self.workspace_dir

    def list_canvas_templates(
        self,
        *,
        query: str = "",
        tag: str | None = None,
    ) -> tuple[list[Any], list[Any]]:
        from ara.core.canvas_templates import discover_canvas_templates, search_canvas_templates

        templates, errors = discover_canvas_templates(self._template_workspace_dir())
        summaries = search_canvas_templates(templates, query=query, tag=tag)
        return summaries, errors

    def get_canvas_template(self, name: str) -> Any:
        from ara.core.canvas_templates import (
            CanvasTemplateError,
            discover_canvas_templates,
            normalize_template_name,
        )

        norm = normalize_template_name(name)
        templates, _errors = discover_canvas_templates(self._template_workspace_dir())
        loaded = templates.get(norm)
        if loaded is None:
            raise CanvasTemplateError(
                "not_found",
                f"Canvas template {norm!r} not found.",
                hint="Call `search_canvas_templates()` or `/canvas templates` to list available templates.",
            )
        return loaded

    async def apply_canvas_template(
        self,
        thread_id: str,
        *,
        name: str,
        actor: Literal["model", "user"] = "user",
        data: Mapping[str, Any] | None = None,
        mode: Literal["replace", "append", "new_page"] | None = None,
        tile_ids: Sequence[str] | None = None,
        page_id: str | None = None,
        page_title: str | None = None,
        on_conflict: Literal["replace", "suffix", "error"] = "suffix",
        reveal_hint: RevealHint = "auto",
        via_active_stream: bool = True,
        publish_live: bool = True,
    ) -> tuple[CanvasCommit, list[SurfaceRecord], Any]:
        from ara.core.canvas_templates import resolve_template_pages_and_data
        from ara.trust import is_project_mcp_trusted, is_workspace_trusted

        loaded = self.get_canvas_template(name)
        template_trusted = loaded.source in ("user", "package") or (
            is_workspace_trusted(self.workspace_dir)
            or is_project_mcp_trusted(self.workspace_dir)
        )
        resolved_groups = resolve_template_pages_and_data(
            loaded.spec,
            data=data,
            tile_ids=tile_ids,
        )
        effective_mode = mode or loaded.spec.default_mode
        pages_spec: list[dict[str, Any]] | None = None
        tile_inputs: list[dict[str, Any]] = []
        if loaded.spec.is_multipage:
            pages_spec = [
                {
                    "id": p_id,
                    "title": p_title,
                    "tiles": [
                        {
                            "surface_id": tile.id,
                            "title": tile.title,
                            "size": tile.size,
                            "catalog_id": tile.catalog_id,
                            "components": tile.components,
                            "data_model": merged_data,
                            "handler_code": tile.handler_code,
                            "tool_bindings": tile.tool_bindings,
                            "trusted_template": template_trusted,
                            "send_data_model": tile.send_data_model,
                        }
                        for tile, merged_data in pairs
                    ],
                }
                for p_id, p_title, pairs in resolved_groups
            ]
        else:
            tile_inputs = [
                {
                    "surface_id": tile.id,
                    "title": tile.title,
                    "size": tile.size,
                    "catalog_id": tile.catalog_id,
                    "components": tile.components,
                    "data_model": merged_data,
                    "handler_code": tile.handler_code,
                    "tool_bindings": tile.tool_bindings,
                    "trusted_template": template_trusted,
                    "send_data_model": tile.send_data_model,
                }
                for _pid, _ptitle, pairs in resolved_groups
                for tile, merged_data in pairs
            ]
        default_new_page_title = (
            page_title or loaded.spec.title or loaded.spec.name.replace("-", " ").replace("_", " ").title()
            if effective_mode == "new_page" and not loaded.spec.is_multipage
            else page_title
        )
        default_new_page_id = (
            page_id or loaded.spec.name
            if effective_mode == "new_page" and not loaded.spec.is_multipage
            else page_id
        )
        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id)
            next_state, commit, created = state.apply_template(
                tiles=tile_inputs,
                pages_spec=pages_spec,
                owner_kind="model",
                actor=actor,
                mode=effective_mode,
                on_conflict=on_conflict,
                target_page_id=default_new_page_id,
                target_page_title=default_new_page_title,
                reveal_hint=reveal_hint,
            )
            await self._commit_surface_state(
                thread_id,
                next_state,
                commit,
                via_active_stream=via_active_stream,
                publish_live=publish_live,
            )
        # Hydrate read-only `on_load` MCP bindings outside the per-thread surface lock.
        created_ids = [rec.instance_id for rec in created]
        if any(
            isinstance(rec.payload, A2UIPayload)
            and any(b.on_load for b in rec.payload.tool_bindings.values())
            for rec in created
        ):
            self._spawn_bg_task(
                self._canvas_bindings.hydrate_on_load(thread_id, created_ids)
            )
        return commit, created, loaded

    async def _commit_extension_apply_template(
        self,
        *,
        thread_id: str,
        template_name: str,
        data: Mapping[str, Any] | None = None,
        mode: Literal["replace", "append", "new_page"] | None = None,
        tile_ids: Sequence[str] | None = None,
        page_id: str | None = None,
        page_title: str | None = None,
        scope_prefix: str | None = None,
        reveal_hint: RevealHint = "auto",
        binding: ExtensionBinding,
    ) -> list[SurfaceRecord]:
        from ara.core.canvas_templates import resolve_template_pages_and_data

        if not self._is_active_extension_uid(binding.ext_instance_uid):
            raise CanvasError(
                "retired_extension",
                f"Retired extension instance {binding.extension_name!r} cannot apply canvas templates.",
            )
        loaded = self.get_canvas_template(template_name)
        resolved_groups = resolve_template_pages_and_data(
            loaded.spec,
            data=data,
            tile_ids=tile_ids,
        )
        effective_mode = mode or loaded.spec.default_mode
        pages_spec: list[dict[str, Any]] | None = None
        tile_inputs: list[dict[str, Any]] = []
        if loaded.spec.is_multipage:
            pages_spec = [
                {
                    "id": p_id,
                    "title": p_title,
                    "tiles": [
                        {
                            "surface_id": f"{binding.extension_name}:{tile.id}",
                            "title": tile.title,
                            "size": tile.size,
                            "catalog_id": tile.catalog_id,
                            "components": tile.components,
                            "data_model": merged_data,
                            "handler_code": tile.handler_code,
                            "send_data_model": tile.send_data_model,
                        }
                        for tile, merged_data in pairs
                    ],
                }
                for p_id, p_title, pairs in resolved_groups
            ]
        else:
            tile_inputs = [
                {
                    "surface_id": f"{binding.extension_name}:{tile.id}",
                    "title": tile.title,
                    "size": tile.size,
                    "catalog_id": tile.catalog_id,
                    "components": tile.components,
                    "data_model": merged_data,
                    "handler_code": tile.handler_code,
                    "send_data_model": tile.send_data_model,
                }
                for _pid, _ptitle, pairs in resolved_groups
                for tile, merged_data in pairs
            ]
        async with self._surface_lock(thread_id):
            if not self._is_active_extension_uid(binding.ext_instance_uid):
                raise CanvasError(
                    "retired_extension",
                    f"Retired extension instance {binding.extension_name!r} cannot apply canvas templates.",
                )
            state = self.get_surface_state(thread_id)
            live_binding = binding.model_copy(
                update={"generation_id": self.plugins.current.generation_id}
            )
            next_state, commit, created = state.apply_template(
                tiles=tile_inputs,
                pages_spec=pages_spec,
                owner_kind="extension",
                actor="extension",
                mode=effective_mode,
                on_conflict="replace",
                target_page_id=page_id,
                target_page_title=page_title,
                extension_binding=live_binding,
                scope_prefix=scope_prefix,
                reveal_hint=reveal_hint,
            )
            await self._commit_surface_state(thread_id, next_state, commit)
            return created

    def save_canvas_template(
        self,
        thread_id: str,
        *,
        name: str,
        title: str | None = None,
        description: str = "",
        tags: Sequence[str] = (),
        scope: Literal["workspace", "user"] = "workspace",
        tile_ids: Sequence[str] | None = None,
        page_id: str | None = None,
        include_data: bool = True,
        default_mode: Literal["replace", "append", "new_page"] = "replace",
        prompt_hint: str | None = None,
        inputs_schema: dict[str, Any] | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        from ara.core.canvas_templates import (
            export_canvas_state_to_template,
            save_canvas_template_file,
        )

        state = self.get_surface_state(thread_id, create_cache=False)
        exported = export_canvas_state_to_template(
            state,
            name=name,
            title=title,
            description=description,
            tags=tags,
            default_mode=default_mode,
            prompt_hint=prompt_hint,
            tile_ids=tile_ids,
            page_id=page_id,
            include_data=include_data,
            inputs_schema=inputs_schema,
        )
        saved_path = save_canvas_template_file(
            exported.spec,
            scope=scope,
            workspace_dir=self._template_workspace_dir(),
            overwrite=overwrite,
        )
        return {
            "ok": True,
            "name": exported.spec.name,
            "scope": scope,
            "path": str(saved_path),
            "pageCount": len(exported.spec.pages) if exported.spec.pages else 1,
            "tileCount": len(exported.spec.all_tiles()),
            "skippedExtensionTiles": exported.skipped_extension_tiles,
        }

    def delete_canvas_template(
        self,
        *,
        name: str,
        scope: Literal["workspace", "user"] = "workspace",
    ) -> Path:
        from ara.core.canvas_templates import delete_canvas_template_file

        return delete_canvas_template_file(
            name,
            scope=scope,
            workspace_dir=self._template_workspace_dir(),
        )

    def _build_canvas_capability(self, thread_id: str) -> CanvasCapability:
        async def _on_render(
            *,
            surface_id: str,
            target: Literal["inline", "canvas"],
            title: str | None,
            components: list[dict[str, Any]],
            data_model: dict[str, Any] | None = None,
            size: TileSize,
            page_id: str | None = None,
            page_title: str | None = None,
            after_id: str | None,
            anchor: TranscriptAnchor | None,
            op_id: str | None,
            handler_code: str | None = None,
            tool_bindings: dict[str, dict[str, Any]] | None = None,
        ) -> tuple[SurfaceToolResult, CanvasCommit | None]:
            async with self._surface_lock(thread_id):
                state = self.get_surface_state(thread_id)
                try:
                    next_state, commit, rec, _ = state.render_surface(
                        surface_id=surface_id,
                        target=target,
                        owner_kind="model",
                        actor="model",
                        title=title,
                        components=components,
                        data_model=data_model,
                        handler_code=handler_code,
                        tool_bindings=tool_bindings,
                        trusted_template=False,
                        size=size,
                        page_id=page_id,
                        page_title=page_title,
                        after_id=after_id,
                        anchor=anchor,
                        op_id=op_id,
                    )
                except CanvasError as exc:
                    return SurfaceToolResult(**exc.to_dict()), None
                if next_state is not state:
                    await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False, publish_live=False)
                comp_ids = (
                    collect_component_ids(rec.payload.components)
                    if isinstance(rec.payload, A2UIPayload)
                    else []
                )
                return (
                    SurfaceToolResult(
                        ok=True,
                        instance_id=rec.instance_id,
                        surface_id=rec.surface_id,
                        placement=rec.placement,
                        page_id=rec.page_id if rec.placement == "canvas" else None,
                        content_rev=rec.content_rev,
                        layout_rev=next_state.layout.layout_rev,
                        component_ids=comp_ids,
                    ),
                    commit,
                )

        async def _on_update(
            *,
            surface_id: str,
            expected_content_rev: int,
            title: str | None,
            components: list[dict[str, Any]] | None = None,
            data_model: dict[str, Any] | None = None,
            data_model_path: str | None = None,
            data_model_value: Any = None,
            has_data_model_path: bool = False,
            remove_component_ids: list[str] | None = None,
            handler_code: str | None = None,
            has_handler_code: bool = False,
            tool_bindings: dict[str, dict[str, Any]] | None = None,
            has_tool_bindings: bool = False,
        ) -> tuple[SurfaceToolResult, CanvasCommit | None]:
            async with self._surface_lock(thread_id):
                state = self.get_surface_state(thread_id)
                try:
                    next_state, commit, rec = state.update_surface(
                        surface_ref=surface_id,
                        actor="model",
                        expected_content_rev=expected_content_rev,
                        title=title,
                        components=components,
                        data_model=data_model,
                        data_model_path=data_model_path,
                        data_model_value=data_model_value if has_data_model_path else _CANVAS_UNSET,
                        handler_code=handler_code if has_handler_code else _CANVAS_UNSET,
                        tool_bindings=tool_bindings if has_tool_bindings else _CANVAS_UNSET,
                        remove_component_ids=remove_component_ids,
                    )
                except CanvasError as exc:
                    return SurfaceToolResult(**exc.to_dict()), None
                if next_state is not state:
                    await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False, publish_live=False)
                comp_ids = (
                    collect_component_ids(rec.payload.components)
                    if isinstance(rec.payload, A2UIPayload)
                    else []
                )
                return (
                    SurfaceToolResult(
                        ok=True,
                        instance_id=rec.instance_id,
                        surface_id=rec.surface_id,
                        placement=rec.placement,
                        content_rev=rec.content_rev,
                        layout_rev=next_state.layout.layout_rev,
                        component_ids=comp_ids,
                    ),
                    commit,
                )

        async def _on_promote(
            *,
            surface_id: str,
            size: TileSize | None,
            page_id: str | None = None,
            page_title: str | None = None,
            after_id: str | None,
            before_id: str | None,
        ) -> tuple[SurfaceToolResult, CanvasCommit | None]:
            async with self._surface_lock(thread_id):
                state = self.get_surface_state(thread_id)
                try:
                    next_state, commit, rec, already = state.promote_surface(
                        surface_ref=surface_id,
                        actor="model",
                        size=size,
                        page_id=page_id,
                        page_title=page_title,
                        after_id=after_id,
                        before_id=before_id,
                    )
                except CanvasError as exc:
                    return SurfaceToolResult(**exc.to_dict()), None
                if next_state is not state:
                    await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False, publish_live=False)
                comp_ids = (
                    collect_component_ids(rec.payload.components)
                    if isinstance(rec.payload, A2UIPayload)
                    else []
                )
                return (
                    SurfaceToolResult(
                        ok=True,
                        instance_id=rec.instance_id,
                        surface_id=rec.surface_id,
                        placement=rec.placement,
                        page_id=rec.page_id,
                        content_rev=rec.content_rev,
                        layout_rev=next_state.layout.layout_rev,
                        component_ids=comp_ids,
                        already_on_canvas=already,
                    ),
                    commit,
                )

        async def _on_arrange(
            *,
            expected_layout_rev: int,
            order: list[str] | None,
            sizes: dict[str, TileSize] | None,
            page_id: str | None = None,
            move_tiles: dict[str, str] | None = None,
        ) -> tuple[CanvasToolResult, CanvasCommit | None]:
            async with self._surface_lock(thread_id):
                state = self.get_surface_state(thread_id)
                try:
                    next_state, commit = state.arrange_canvas(
                        actor="model",
                        expected_layout_rev=expected_layout_rev,
                        order=order,
                        sizes=sizes,
                        page_id=page_id,
                        move_tiles=move_tiles,
                    )
                except CanvasError as exc:
                    return CanvasToolResult(**exc.to_dict()), None
                if next_state is not state:
                    await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False, publish_live=False)
                return (
                    CanvasToolResult(
                        ok=True,
                        layout_rev=next_state.layout.layout_rev,
                        order=[
                            next_state.surfaces[iid].surface_id
                            for iid in next_state.layout.order
                            if iid in next_state.surfaces
                        ],
                    ),
                    commit,
                )

        async def _on_manage_pages(
            *,
            action: Literal["create", "rename", "reorder", "remove", "move_tile"],
            page_id: str | None = None,
            title: str | None = None,
            page_order: list[str] | None = None,
            surface_id: str | None = None,
            target_page_id: str | None = None,
            target_page_title: str | None = None,
            move_tiles_to: str | None = None,
            after_page_id: str | None = None,
        ) -> tuple[Any, CanvasCommit | None]:
            from ara.core.a2ui import CanvasPageToolResult

            async with self._surface_lock(thread_id):
                state = self.get_surface_state(thread_id)
                commit: CanvasCommit | None = None
                next_state = state
                res_page_id: str | None = page_id
                try:
                    if action == "create":
                        if not title or not title.strip():
                            raise CanvasError("invalid_page_title", "Provide `title` when creating a page.")
                        next_state, commit, created_page = state.create_page(
                            title=title,
                            page_id=page_id,
                            after_page_id=after_page_id,
                            actor="model",
                        )
                        res_page_id = created_page.id
                    elif action == "rename":
                        if not page_id or not title:
                            raise CanvasError("invalid_args", "Provide `page_id` and `title` to rename a page.")
                        next_state, commit, renamed = state.rename_page(
                            page_id=page_id,
                            title=title,
                            actor="model",
                        )
                        res_page_id = renamed.id
                    elif action == "reorder":
                        if not page_order:
                            raise CanvasError("invalid_args", "Provide `page_order` to reorder pages.")
                        next_state, commit = state.reorder_pages(
                            page_order=page_order,
                            actor="model",
                        )
                    elif action == "remove":
                        if not page_id:
                            raise CanvasError("invalid_args", "Provide `page_id` to remove a page.")
                        next_state, commit = state.remove_page(
                            page_id=page_id,
                            move_tiles_to=move_tiles_to,
                            actor="model",
                        )
                    elif action == "move_tile":
                        if not surface_id or not target_page_id:
                            raise CanvasError(
                                "invalid_args",
                                "Provide `surface_id` and `target_page_id` to move a tile.",
                            )
                        next_state, commit, moved_rec = state.move_tile_to_page(
                            surface_ref=surface_id,
                            target_page_id=target_page_id,
                            target_page_title=target_page_title,
                            actor="model",
                        )
                        res_page_id = moved_rec.page_id
                except CanvasError as exc:
                    return (
                        CanvasPageToolResult(
                            ok=False,
                            code=exc.code,
                            message=exc.message,
                            hint=exc.hint,
                            action=action,
                        ),
                        None,
                    )
                if next_state is not state and commit is not None:
                    await self._commit_surface_state(
                        thread_id, next_state, commit, via_active_stream=False, publish_live=False
                    )
                pages_out = [
                    {
                        "id": p.id,
                        "title": p.title,
                        "tile_ids": [
                            next_state.surfaces[iid].surface_id
                            for iid in p.order
                            if iid in next_state.surfaces
                        ],
                    }
                    for p in next_state.layout.pages
                ]
                return (
                    CanvasPageToolResult(
                        ok=True,
                        action=action,
                        page_id=res_page_id,
                        layout_rev=next_state.layout.layout_rev,
                        pages=pages_out,
                    ),
                    commit,
                )

        async def _on_remove(*, surface_id: str) -> tuple[SurfaceToolResult, CanvasCommit | None]:
            async with self._surface_lock(thread_id):
                state = self.get_surface_state(thread_id)
                try:
                    next_state, commit, rec, _ = state.remove_surface(
                        surface_ref=surface_id,
                        actor="model",
                    )
                except CanvasError as exc:
                    return SurfaceToolResult(**exc.to_dict()), None
                if next_state is not state:
                    await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False, publish_live=False)
                return (
                    SurfaceToolResult(
                        ok=True,
                        instance_id=rec.instance_id if rec else None,
                        surface_id=rec.surface_id if rec else surface_id,
                        placement="removed",
                        layout_rev=next_state.layout.layout_rev,
                    ),
                    commit,
                )

        async def _on_read(
            *,
            surface_id: str | None,
            offset: int,
            limit: int,
        ) -> CanvasReadResult:
            state = self.get_surface_state(thread_id)
            if surface_id is not None:
                rec = state.get_active(surface_id)
                if rec is None:
                    return CanvasReadResult(
                        ok=False,
                        code="not_found",
                        message=f"Surface {surface_id!r} not found.",
                        canvas_rev=state.canvas_rev,
                        layout_rev=state.layout.layout_rev,
                        user_arranged=state.layout.user_arranged,
                    )
                return CanvasReadResult(
                    ok=True,
                    canvas_rev=state.canvas_rev,
                    layout_rev=state.layout.layout_rev,
                    user_arranged=state.layout.user_arranged,
                    total_canvas_tiles=len(state.layout.order),
                    surface=rec.model_dump(mode="json", exclude_none=True),
                )
            canvas_recs = state.active_canvas_records()
            capped_limit = max(1, min(limit, 50))
            page = canvas_recs[max(0, offset) : max(0, offset) + capped_limit]
            tiles = [
                {
                    "instance_id": r.instance_id,
                    "surface_id": r.surface_id,
                    "owner_kind": r.owner_kind,
                    "title": r.payload.title,
                    "size": r.size,
                    "page_id": r.page_id,
                    "content_rev": r.content_rev,
                    "stale": r.stale,
                    "component_ids": (
                        collect_component_ids(r.payload.components)
                        if isinstance(r.payload, A2UIPayload)
                        else []
                    ),
                }
                for r in page
            ]
            pages_info = [
                {
                    "id": p.id,
                    "title": p.title,
                    "tile_ids": [
                        state.surfaces[iid].surface_id
                        for iid in p.order
                        if iid in state.surfaces
                    ],
                }
                for p in state.layout.pages
            ]
            recent_inline = [
                {
                    "instance_id": r.instance_id,
                    "surface_id": r.surface_id,
                    "owner_kind": r.owner_kind,
                    "title": r.payload.title,
                }
                for r in state.active_inline_records()[-10:]
            ]
            return CanvasReadResult(
                ok=True,
                canvas_rev=state.canvas_rev,
                layout_rev=state.layout.layout_rev,
                user_arranged=state.layout.user_arranged,
                total_canvas_tiles=len(canvas_recs),
                pages=pages_info,
                tiles=tiles,
                recent_inline=recent_inline,
            )

        async def _on_test_action(
            *,
            surface_id: str,
            action: str,
            state: dict[str, Any] | None = None,
            context: dict[str, Any] | None = None,
        ) -> SurfaceActionTestResult:
            from ara.core.a2ui import SurfaceActionTestResult
            from ara.core.surface_runtime import SurfaceHandlerError

            cur_state = self.get_surface_state(thread_id)
            rec = cur_state.get_active(surface_id)
            if rec is None:
                return SurfaceActionTestResult(ok=False, error=f"Surface {surface_id!r} not found.")
            if not isinstance(rec.payload, A2UIPayload):
                return SurfaceActionTestResult(ok=False, error=f"Surface {surface_id!r} is not an A2UI surface.")
            if not rec.payload.handler_code:
                return SurfaceActionTestResult(
                    ok=True,
                    mode="prompt",
                    handled=False,
                    message="No handler_code attached; this action dispatches as a prompt-only turn.",
                )
            test_state = state if isinstance(state, dict) else dict(rec.payload.data_model)
            try:
                outcome = await self._surface_handler_runner.execute(
                    rec.payload.handler_code,
                    action=action,
                    state=test_state,
                    context=dict(context or {}),
                )
            except SurfaceHandlerError as exc:
                return SurfaceActionTestResult(ok=False, handled=True, valid_update=False, error=str(exc))

            if not outcome.handled:
                return SurfaceActionTestResult(
                    ok=True,
                    mode="prompt",
                    handled=False,
                    message="Handler returned None; this action falls through to a prompt-only turn.",
                )

            if outcome.has_state_mutation and rec.placement == "canvas":
                try:
                    cur_state.update_surface(
                        surface_ref=rec.instance_id,
                        actor="user",
                        components=outcome.components,
                        remove_component_ids=outcome.remove_component_ids,
                        data_model=outcome.data_model,
                        title=outcome.title,
                    )
                except CanvasError as exc:
                    return SurfaceActionTestResult(
                        ok=False,
                        mode="code+prompt" if outcome.prompt else "code",
                        handled=True,
                        data_model=outcome.data_model,
                        title=outcome.title,
                        message=outcome.message,
                        prompt=outcome.prompt,
                        valid_update=False,
                        error=exc.message,
                    )

            return SurfaceActionTestResult(
                ok=True,
                mode="code+prompt" if outcome.prompt else "code",
                handled=True,
                data_model=outcome.data_model,
                title=outcome.title,
                message=outcome.message,
                prompt=outcome.prompt,
                valid_update=True,
            )

        async def _on_search_templates(
            *,
            query: str = "",
            tag: str | None = None,
        ) -> Any:
            from ara.core.a2ui import CanvasTemplateSearchResult

            summaries, errors = self.list_canvas_templates(query=query, tag=tag)
            return CanvasTemplateSearchResult(
                ok=True,
                templates=[s.model_dump(mode="json", by_alias=True) for s in summaries],
                errors=[e.model_dump(mode="json") for e in errors],
            )

        async def _on_describe_template(*, name: str) -> Any:
            from ara.core.a2ui import CanvasTemplateDescribeResult

            try:
                loaded = self.get_canvas_template(name)
            except CanvasError as exc:
                return CanvasTemplateDescribeResult(
                    ok=False,
                    code=exc.code,
                    message=exc.message,
                )
            return CanvasTemplateDescribeResult(
                ok=True,
                template=loaded.to_detail_dict(),
            )

        async def _on_apply_template(
            *,
            name: str,
            data: dict[str, Any] | None = None,
            mode: Literal["replace", "append", "new_page"] | None = None,
            tile_ids: list[str] | None = None,
            page_id: str | None = None,
            page_title: str | None = None,
        ) -> tuple[Any, CanvasCommit | None]:
            from ara.core.a2ui import CanvasTemplateApplyResult

            try:
                commit, created, loaded = await self.apply_canvas_template(
                    thread_id,
                    name=name,
                    actor="model",
                    data=data,
                    mode=mode,
                    tile_ids=tile_ids,
                    page_id=page_id,
                    page_title=page_title,
                    via_active_stream=False,
                    publish_live=False,
                )
            except CanvasError as exc:
                return (
                    CanvasTemplateApplyResult(
                        ok=False,
                        code=exc.code,
                        message=exc.message,
                        hint=exc.hint,
                        template_name=name,
                    ),
                    None,
                )
            return (
                CanvasTemplateApplyResult(
                    ok=True,
                    template_name=loaded.spec.name,
                    mode=mode or loaded.spec.default_mode,
                    layout_rev=commit.layout.layout_rev,
                    tiles=[
                        {
                            "instance_id": r.instance_id,
                            "surface_id": r.surface_id,
                            "page_id": r.page_id,
                            "title": r.payload.title,
                            "size": r.size,
                            "content_rev": r.content_rev,
                        }
                        for r in created
                    ],
                ),
                commit,
            )

        async def _on_save_template(
            *,
            name: str,
            title: str | None = None,
            description: str = "",
            tags: list[str] | None = None,
            scope: Literal["workspace", "user"] = "workspace",
            tile_ids: list[str] | None = None,
            page_id: str | None = None,
            include_data: bool = True,
            default_mode: Literal["replace", "append", "new_page"] = "replace",
            prompt_hint: str | None = None,
            inputs_schema: dict[str, Any] | None = None,
            overwrite: bool = False,
        ) -> Any:
            from ara.core.a2ui import CanvasTemplateSaveResult

            try:
                saved = self.save_canvas_template(
                    thread_id,
                    name=name,
                    title=title,
                    description=description,
                    tags=tags or (),
                    scope=scope,
                    tile_ids=tile_ids,
                    page_id=page_id,
                    include_data=include_data,
                    default_mode=default_mode,
                    prompt_hint=prompt_hint,
                    inputs_schema=inputs_schema,
                    overwrite=overwrite,
                )
            except CanvasError as exc:
                return CanvasTemplateSaveResult(
                    ok=False,
                    code=exc.code,
                    message=exc.message,
                    hint=exc.hint,
                    name=name,
                    scope=scope,
                )
            return CanvasTemplateSaveResult(
                ok=True,
                name=saved["name"],
                scope=saved["scope"],
                path=saved["path"],
                tile_count=saved["tileCount"],
                skipped_extension_tiles=list(saved["skippedExtensionTiles"]),
            )

        def _get_manifest() -> str:
            parts: list[str] = []
            surface_manifest = self.get_surface_state(thread_id).format_agent_manifest()
            if surface_manifest:
                parts.append(surface_manifest)
            presence_manifest = self._canvas_presence.format_presence_manifest(thread_id)
            if presence_manifest:
                parts.append(presence_manifest)
            try:
                tpls, _errs = self.list_canvas_templates()
            except Exception:
                tpls = []
            if tpls:
                preview = ", ".join(t.name for t in tpls[:12])
                extra = f" (+{len(tpls) - 12} more)" if len(tpls) > 12 else ""
                parts.append(
                    f"Canvas templates available ({len(tpls)}): {preview}{extra}. "
                    "Use `describe_canvas_template` / `apply_canvas_template`."
                )
            return "\n".join(parts)

        def _get_turn_index() -> int:
            return len(list_user_turns(self._get_canonical_history(thread_id) or ()))

        return CanvasCapability(
            thread_id=thread_id,
            on_render=_on_render,
            on_update=_on_update,
            on_promote=_on_promote,
            on_arrange=_on_arrange,
            on_remove=_on_remove,
            on_read=_on_read,
            on_test_action=_on_test_action,
            on_manage_pages=_on_manage_pages,
            on_search_templates=_on_search_templates,
            on_describe_template=_on_describe_template,
            on_apply_template=_on_apply_template,
            on_save_template=_on_save_template,
            allow_save_templates=self._allow_extensions,
            get_manifest=_get_manifest,
            get_turn_index=_get_turn_index,
        )

    async def start(self) -> None:
        """Start initial extension lifespans (idempotent; safe for server lifespan & TUI mount)."""
        if self._started or self._closed:
            return
        async with self._start_lock:
            if self._started or self._closed:
                return
            task = asyncio.current_task()
            async with self._reload_lock:
                if self._started or self._closed:
                    return
                initial_gen = self.plugins.current
                self._inflight_generations[initial_gen.generation_id] = initial_gen
                if task is not None:
                    self._inflight_lifecycle_tasks.add(task)

            cleanup_exts: list[LoadedExtension] = []
            try:
                started_gen, start_errors = await self._start_generation(initial_gen)
                async with self._reload_lock:
                    self._inflight_generations.pop(initial_gen.generation_id, None)
                    if self._closed or self.plugins.current.generation_id > initial_gen.generation_id:
                        keep_ids = set() if self._closed else self._referenced_extension_ids()
                        cleanup_exts = [
                            ext for ext in started_gen.extensions if id(ext) not in keep_ids
                        ]
                    else:
                        if start_errors:
                            self.plugins.commit(started_gen)
                        self._bind_generation_hosts(self.plugins.current, update_existing=True)
                        self._started = True
                if cleanup_exts:
                    await self._stop_extensions(cleanup_exts)
            finally:
                self._inflight_generations.pop(initial_gen.generation_id, None)
                if task is not None:
                    self._inflight_lifecycle_tasks.discard(task)

    async def request_reload(self) -> ReloadResult:
        """Reload extensions, prompts, and MCP servers using refcounted generation snapshots.

        Never holds `_reload_lock` across lifespan `start()`/`stop()` so lifespans
        or hooks cannot deadlock on reload. Active turns/commands keep their leased
        generation until they finish; new turns/commands immediately see the new generation.
        """
        task = asyncio.current_task()
        async with self._reload_lock:
            if self._closed:
                active_gen = self.plugins.current
                return ReloadResult(
                    loaded=[],
                    plugins=[],
                    prompts=[],
                    errors=list(active_gen.errors),
                    untrusted_workspace=active_gen.untrusted_workspace,
                    untrusted_items=list(active_gen.untrusted_items),
                    applies_next_turn=False,
                )
            builtins_override = (
                self._build_managed_builtins()
                if (self._owns_registry and self._allow_extensions)
                else None
            )
            candidate, _ = self.plugins.prepare(
                base_tool_names=self._base_agent_tool_names,
                builtins_override=builtins_override,
            )
            self._inflight_generations[candidate.generation_id] = candidate
            if task is not None:
                self._inflight_lifecycle_tasks.add(task)

        old_gen: PluginGeneration | None = None
        cleanup_exts: list[LoadedExtension] = []
        committed = False
        reconcile_task: asyncio.Task[Any] | None = None
        try:
            # Start only new/changed lifespans outside `_reload_lock`.
            started_gen, _start_errors = await self._start_generation(candidate)

            async with self._reload_lock:
                self._inflight_generations.pop(candidate.generation_id, None)
                if self._closed or self.plugins.current.generation_id > started_gen.generation_id:
                    # Runtime closed or a newer reload already committed; stop unreferenced lifespans.
                    keep_ids = set() if self._closed else self._referenced_extension_ids()
                    active_gen = self.plugins.current
                    cleanup_exts = [
                        ext for ext in started_gen.extensions if id(ext) not in keep_ids
                    ]
                else:
                    if builtins_override is not None:
                        self.plugins.set_builtins(builtins_override)
                    old_gen = self.plugins.commit(started_gen)
                    self._bind_generation_hosts(started_gen, update_existing=True)
                    self._started = True
                    active_gen = started_gen
                    committed = True
                    reconcile_task = self._spawn_bg_task(self._reconcile_surfaces_after_reload())
                    if old_gen is not None:
                        self._schedule_generation_retire(old_gen)

            if cleanup_exts:
                await self._stop_extensions(cleanup_exts)
            if reconcile_task is not None:
                await asyncio.shield(reconcile_task)
        finally:
            self._inflight_generations.pop(candidate.generation_id, None)
            if task is not None:
                self._inflight_lifecycle_tasks.discard(task)

        result = ReloadResult(
            loaded=[e.name for e in active_gen.extensions] if not self._closed else [],
            plugins=active_gen.summaries() if not self._closed else [],
            prompts=sorted(active_gen.prompts.keys()) if not self._closed else [],
            errors=list(active_gen.errors),
            untrusted_workspace=active_gen.untrusted_workspace,
            untrusted_items=list(active_gen.untrusted_items),
            applies_next_turn=bool(self._active_queues) if committed else False,
        )

        if self._closed:
            return result

        # Notify reload listeners (e.g. WebAssetIndex) before broadcasting to clients.
        for cb in list(self._reload_listeners):
            try:
                res = cb(result)
                if inspect.isawaitable(res):
                    await res
            except Exception:
                pass

        self.broadcast_event(
            CustomEvent(
                name=PLUGINS_RELOADED_EVENT_NAME,
                value=result.model_dump(mode="json"),
            )
        )
        self.broadcast_event(self.status_snapshot_event())
        return result

    def add_reload_listener(self, callback: Callable[[ReloadResult], Any]) -> None:
        """Register a listener invoked whenever `request_reload()` swaps generations."""
        if callback not in self._reload_listeners:
            self._reload_listeners.append(callback)

    def remove_reload_listener(self, callback: Callable[[ReloadResult], Any]) -> None:
        try:
            self._reload_listeners.remove(callback)
        except ValueError:
            pass

    def add_event_listener(self, callback: Callable[[BaseEvent], Any]) -> None:
        """Subscribe to background AG-UI events published outside an active turn."""
        if callback not in self._event_listeners:
            self._event_listeners.append(callback)

    def remove_event_listener(self, callback: Callable[[BaseEvent], Any]) -> None:
        """Unsubscribe a previously registered background event listener."""
        try:
            self._event_listeners.remove(callback)
        except ValueError:
            pass

    def add_wakeup_listener(self, callback: Callable[..., Any]) -> None:
        """Subscribe to prompt wakeups (e.g., from background MCP push events)."""
        if callback not in self._wakeup_listeners:
            self._wakeup_listeners.append(callback)

    def remove_wakeup_listener(self, callback: Callable[..., Any]) -> None:
        """Unsubscribe a previously registered wakeup listener."""
        try:
            self._wakeup_listeners.remove(callback)
        except ValueError:
            pass

    def _lock_for_thread(self, thread_id: str) -> asyncio.Lock:
        lock = self._thread_locks.get(thread_id)
        if lock is None:
            lock = asyncio.Lock()
            self._thread_locks[thread_id] = lock
        return lock

    def _is_thread_running(self, thread_id: str) -> bool:
        lock = self._thread_locks.get(thread_id)
        return bool(lock is not None and lock.locked())

    @property
    def active_thread_ids(self) -> list[str]:
        """Thread IDs currently executing a turn inside this runtime."""
        return list(self._active_queues.keys())

    def broadcast_event(self, event: BaseEvent) -> None:
        """Broadcast a project-wide event to BOTH `_journal` (global) and all `_event_listeners`.

        Unlike `publish_event()`, global broadcasts are never swallowed by an
        active command sink or single turn queue.
        """
        self._record_journal_event("", event)
        for cb in list(self._event_listeners):
            try:
                res = cb(event)
                if inspect.isawaitable(res):
                    self._spawn_bg_task(res)
            except Exception:
                pass

    def publish_event(self, event: BaseEvent, *, thread_id: str | None = None) -> None:
        """Emit an AG-UI event into the matching active turn queue or to background listeners."""
        active_q: asyncio.Queue[BaseEvent | None] | None = None
        if thread_id is not None:
            active_q = self._active_queues.get(thread_id)
        elif len(self._active_queues) == 1:
            active_q = next(iter(self._active_queues.values()))
        if active_q is not None:
            active_q.put_nowait(event)
            return
        for cb in list(self._event_listeners):
            try:
                res = cb(event)
                if inspect.isawaitable(res):
                    self._spawn_bg_task(res)
            except Exception:
                pass

    async def _dispatch_extension_prompt(
        self, prompt: str, *, thread_id: str | None = None
    ) -> None:
        """Single-owner prompt submission for extensions (commands, actions, and MCP push wakes)."""
        target_tid = thread_id or self._thread_id
        # If an interactive client (local or remote TUI) owns `target_tid`, let it submit once.
        if self._wakeup_listeners and self.trigger_wakeup(prompt, thread_id=target_tid):
            return
        if self._is_thread_running(target_tid):
            self.enqueue_prompt(target_tid, prompt, kind="followUp")
        else:
            self.start_thread_run(target_tid, prompt=prompt)

    def trigger_wakeup(self, prompt: str, *, thread_id: str | None = None) -> bool:
        """Deliver a background wakeup prompt scoped to `thread_id` (or active thread).

        Returns True when at least one listener accepted the wakeup (listeners may
        return `False` explicitly to indicate the thread did not match their filter).
        """
        from ara.telemetry import _THREAD_ID_VAR

        target_thread = thread_id or _THREAD_ID_VAR.get() or self._thread_id
        delivered = False
        for cb in list(self._wakeup_listeners):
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
                    self._spawn_bg_task(res)
            except Exception:
                pass
        return delivered

    @property
    def thread_id(self) -> str:
        return self._thread_id

    @property
    def agent_name(self) -> str:
        name = getattr(self._agent, "name", None)
        return str(name).strip() if name else "ara"

    @property
    def model_label(self) -> str:
        return self._model_label

    @property
    def model_display_name(self) -> str:
        return format_model_display_name(self._model_label)

    @property
    def context_window(self) -> int | None:
        return self._context_window

    @property
    def reasoning_effort(self) -> str | None:
        return self._reasoning_effort

    def _detect_default_reasoning_effort(self) -> str | None:
        settings = getattr(self._agent, "model_settings", None)
        if not isinstance(settings, dict):
            return None
        raw = settings.get("thinking")
        if raw is False:
            return "none"
        if isinstance(raw, str):
            try:
                return normalize_reasoning_effort(raw)
            except ValueError:
                return None
        return None

    def set_reasoning_effort(self, effort: str | bool | None) -> str | None:
        """Override reasoning/thinking effort for subsequent turns (`None` resets to default)."""
        new_effort = normalize_reasoning_effort(effort)
        if new_effort != self._reasoning_effort:
            self._reasoning_effort = new_effort
            self._broadcast_runtime_settings()
        return self._reasoning_effort

    def _build_run_model_settings(
        self, reasoning_effort: str | None = None, *, use_default: bool = True
    ) -> ModelSettings | None:
        eff = self._reasoning_effort if (reasoning_effort is None and use_default) else reasoning_effort
        if eff is None:
            return None
        thinking: ThinkingLevel = (
            False
            if eff == "none"
            else cast(ThinkingLevel, eff)
        )
        return ModelSettings(thinking=thinking)

    @property
    def permission_mode(self) -> PermissionMode:
        return self._permission_mode

    def set_permission_mode(self, mode: PermissionMode) -> None:
        changed = self._permission_mode != mode
        self._permission_mode = mode
        if self._enable_permissions:
            self._permissions_cap = Permissions(mode=mode)
        if changed:
            self._broadcast_runtime_settings()

    def _broadcast_runtime_settings(self) -> None:
        self.broadcast_event(CustomEvent(
            name=RUNTIME_SETTINGS_EVENT_NAME,
            value={"reasoningEffort": self.reasoning_effort, "permissionMode": self.permission_mode},
        ))

    def _init_model(self, model: str | Model | None) -> None:
        if model is None:
            agent_model = self._agent.model
            if isinstance(agent_model, Model):
                self._model_label = f"{agent_model.system}:{agent_model.model_name}"
                self._context_window = _resolve_context_window(agent_model, self._model_label)
            elif isinstance(agent_model, str):
                self._model_label = agent_model
                self._context_window = _resolve_context_window(None, agent_model)
            return

        if isinstance(model, str):
            self.set_model(model)
        else:
            self._model_override = model
            self._model_label = f"{model.system}:{model.model_name}"
            self._context_window = _resolve_context_window(model, self._model_label)

    def set_model(self, model_ref: str) -> str:
        """Resolve and activate a new `<provider:model>` for subsequent turns."""
        resolved = resolve_model(model_ref) if is_ara_model(model_ref) else infer_model(model_ref)
        self._model_override = resolved
        self._model_label = model_ref
        self._context_window = _resolve_context_window(resolved, model_ref)
        return self._model_label

    @property
    def session_store(self) -> SessionStore | None:
        return self._session_store

    def save_session(
        self,
        *,
        messages: Sequence[ModelMessage] | None = None,
        thread_id: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        use_default_effort: bool = True,
        run_outcome: RunOutcome | None = None,
        agent_name: str | None = None,
        clear_active_step: bool = False,
    ) -> SessionSummary | None:
        """Persist current conversation history when persistence is enabled.

        `run_outcome` stamps how the run that produced this history ended, in the same write.
        """
        if self._session_store is None:
            return None
        hist = list(self.message_history if messages is None else messages)
        if not hist:
            return None
        tid = thread_id or self._thread_id
        wt = self._thread_worktrees.get(tid)
        surfaces = self._a2ui_stores.get(tid)
        summary = self._session_store.save(
            session_id=tid,
            workspace_dir=self.workspace_dir,
            agent_name=agent_name or self._default_profile.name,
            clear_active_step=clear_active_step,
            model=model or self._model_label,
            reasoning_effort=(
                self._reasoning_effort
                if (reasoning_effort is None and use_default_effort)
                else reasoning_effort
            ),
            messages=hist,
            model_surfaces=surfaces.model_checkpoint() if surfaces is not None else None,
            worktree_path=str(wt[0]) if wt else None,
            branch=wt[1] if wt else None,
            lifecycle=(
                {"last_run_status": run_outcome, "last_run_completed_at": datetime.now(UTC)}
                if run_outcome is not None
                else None
            ),
        )
        if not should_measure_op():
            log_event(
                logger,
                logging.DEBUG,
                "Saved session",
                event="session.save",
                session_id=summary.session_id,
                count=summary.message_count,
                model=summary.model,
            )
        return summary

    def list_sessions(
        self,
        *,
        all_workspaces: bool = False,
        query: str | None = None,
        include_archived: bool = True,
        limit: int = 50,
    ) -> list[SessionSummary]:
        """List persisted sessions newest-first."""
        store = self._session_store or SessionStore()
        return store.list(
            workspace_dir=None if all_workspaces else self.workspace_dir,
            query=query,
            include_archived=include_archived,
            limit=limit,
        )

    def get_session(self, session_id: str) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        """Read a persisted session WITHOUT mutating runtime-global thread/model state."""
        store = self._session_store or SessionStore()
        summary, messages = store.load(session_id)
        if summary.session_id not in self._thread_histories:
            self._thread_histories[summary.session_id] = list(messages)
        if summary.worktree_path and summary.branch and Path(summary.worktree_path).is_dir():
            self._thread_worktrees.setdefault(
                summary.session_id, (Path(summary.worktree_path), summary.branch)
            )
        return summary, self._snapshot_with_surfaces(summary.session_id, messages)

    def _broadcast_session_updated(self, summary: SessionSummary) -> None:
        self._record_journal_event(
            "",
            CustomEvent(
                name=SESSION_UPDATED_EVENT_NAME,
                value={"summary": summary.model_dump(mode="json")},
            ),
        )

    def create_session(
        self,
        session_id: str | None = None,
        *,
        title: str | None = None,
        agent: str | None = None,
    ) -> SessionSummary:
        """Create and persist an empty session immediately (idempotent if already persisted)."""
        tid = (session_id or str(uuid4())).strip()
        store = self._session_store or SessionStore()
        existing = self.owned_session(tid)
        if existing is not None and (existing.message_count or agent is None):
            if agent is not None:
                self._resolve_thread_profile(tid, requested_agent=agent)
            return existing
        profile = self._resolve_thread_profile(tid, requested_agent=agent)
        chat_dir = None
        if self.is_chats_worker and existing is None:
            from ara.core.context_store import allocate_chat

            chat_dir = str(allocate_chat(tid).workspace)
        wt = self._thread_worktrees.get(tid)
        summary = store.save(
            session_id=tid,
            workspace_dir=self.workspace_dir,
            agent_name=profile.name,
            project_id="scratch" if self.is_chats_worker else None,
            thread_workspace_dir=chat_dir,
            model=self._model_label,
            reasoning_effort=self._reasoning_effort,
            messages=self._thread_histories.get(tid, ()),
            title=title,
            worktree_path=str(wt[0]) if wt else None,
            branch=wt[1] if wt else None,
            record_metrics=False,
            create_only=existing is None,
        )
        if summary.workspace_dir != str(self.workspace_dir):
            raise FileNotFoundError("Session not found.")
        if summary.message_count == 0:
            self._thread_histories.setdefault(tid, [])
        self._broadcast_session_updated(summary)
        return summary

    async def create_session_async(self, session_id: str | None, *, title: str | None, agent: str | None):
        tid = _validate_session_id((session_id or str(uuid4())).strip())
        async with self._lock_for_thread(tid):
            return self.create_session(tid, title=title, agent=agent)

    def _ensure_session_persisted_for_prompt(
        self,
        thread_id: str,
        prompt: str,
        *,
        model: str,
        reasoning_effort: str | None,
        use_default_effort: bool,
        existing_messages: Sequence[ModelMessage],
        pending_messages: Sequence[ModelMessage] | None = None,
        agent_name: str | None = None,
        active_step: tuple[str, str, datetime] | None = None,
    ) -> SessionSummary | None:
        """Persist a thread (including the submitted user prompt) at turn start so mid-turn errors or crashes never lose it."""
        if self._session_store is None:
            return None
        derived = derive_title_from_text(prompt)
        messages_to_persist = pending_messages if pending_messages is not None else existing_messages
        wt = self._thread_worktrees.get(thread_id)
        try:
            existing = self._session_store.load_meta(thread_id, exact=True)
        except FileNotFoundError:
            return self._session_store.save(
                session_id=thread_id,
                workspace_dir=self.workspace_dir,
                agent_name=agent_name or self._default_profile.name,
                active_step=active_step,
                recovery_notice=None,
                model=model,
                reasoning_effort=(
                    self._reasoning_effort
                    if (reasoning_effort is None and use_default_effort)
                    else reasoning_effort
                ),
                messages=messages_to_persist,
                title=derived or None,
                worktree_path=str(wt[0]) if wt else None,
                branch=wt[1] if wt else None,
                record_metrics=False,
            )
        if active_step is not None or pending_messages is not None or (not existing.title and derived):
            return self._session_store.save(
                session_id=thread_id,
                workspace_dir=self.workspace_dir,
                agent_name=agent_name or self._default_profile.name,
                active_step=active_step,
                recovery_notice=None,
                model=model,
                reasoning_effort=(
                    self._reasoning_effort
                    if (reasoning_effort is None and use_default_effort)
                    else reasoning_effort
                ),
                messages=messages_to_persist,
                title=None if existing.title else (derived or None),
                worktree_path=str(wt[0]) if wt else None,
                branch=wt[1] if wt else None,
                record_metrics=False,
            )
        return None

    def update_session(
        self,
        session_id: str,
        *,
        title: str | None = None,
        pinned: bool | None = None,
        archived: bool | None = None,
        settled: bool | None = None,
        snoozed_until: datetime | None = None,
        clear_snooze: bool = False,
        visited: bool = False,
        unread: bool = False,
        exact: bool = True,
    ) -> SessionSummary:
        """Atomically update persisted session metadata and thread lifecycle state.

        Lifecycle arguments: `settled` folds the thread away (and drops any snooze) or brings
        it back; `snoozed_until` hides it until then (and un-settles it); `clear_snooze` wakes
        it now; `visited` marks the latest run as seen; `unread` marks it unseen again.
        Settling or snoozing is itself an acknowledgement, so both also mark the run as seen.
        """
        store = self._session_store or SessionStore()
        now = datetime.now(UTC)
        lifecycle: dict[str, Any] = {}
        if settled is not None or unread:
            existing = store.load_meta(session_id, exact=exact)
        if settled is True:
            # Re-settling an already settled thread keeps its place on the shelf.
            lifecycle.update(
                settled=True,
                settled_at=existing.settled_at if existing.settled and existing.settled_at else now,
                snoozed_until=None,
            )
        elif settled is False:
            lifecycle.update(settled=False, settled_at=None, unsettled_at=now)
        if snoozed_until is not None:
            lifecycle.update(snoozed_until=snoozed_until, settled=False, settled_at=None)
        elif clear_snooze:
            lifecycle["snoozed_until"] = None
        if visited or settled is True or snoozed_until is not None:
            lifecycle["last_visited_at"] = now
        elif unread:
            completed_at = existing.last_run_completed_at
            lifecycle["last_visited_at"] = (
                completed_at - timedelta(milliseconds=1) if completed_at is not None else None
            )
        summary = store.update_meta(
            session_id,
            title=title,
            pinned=pinned,
            archived=archived,
            lifecycle=lifecycle or None,
            exact=exact,
        )
        self._broadcast_session_updated(summary)
        return summary

    def _record_run_lifecycle(self, thread_id: str, outcome: RunOutcome | None) -> None:
        """Persist run-driven lifecycle changes: a new run brings a settled or snoozed thread
        back (`outcome=None`), and a finished run stamps what the unread state derives from."""
        store = self._session_store
        if store is None:
            return
        try:
            if outcome is None:
                meta = store.load_meta(thread_id, exact=True)
                if not meta.settled and meta.snoozed_until is None:
                    return  # the common case: no file rewrite at run start
                lifecycle: dict[str, Any] = {
                    "settled": False,
                    "settled_at": None,
                    "unsettled_at": datetime.now(UTC),
                    "snoozed_until": None,
                }
            else:
                lifecycle = {
                    "last_run_status": outcome,
                    "last_run_completed_at": datetime.now(UTC),
                }
            summary = store.update_meta(thread_id, lifecycle=lifecycle, exact=True)
        except (FileNotFoundError, ValueError, OSError):
            return  # never persisted (or unreadable): there is no thread row to update
        self._broadcast_session_updated(summary)

    def delete_session(self, session_id: str, *, exact: bool = False) -> bool:
        """Delete a persisted session by exact ID (or unambiguous prefix when `exact=False`).

        Refuses deletion (`ValueError`) only while a turn is actively running on
        that session. Deleting the currently loaded idle session resets the
        runtime to a fresh thread ID.
        """
        cleaned = session_id.strip()
        if self._is_thread_running(cleaned):
            raise ValueError("Cannot delete a session while a turn is actively running.")
        store = self._session_store or SessionStore()
        if not exact:
            try:
                cleaned = store._resolve_path(cleaned).stem
            except FileNotFoundError:
                return False
            if self._is_thread_running(cleaned):
                raise ValueError("Cannot delete a session while a turn is actively running.")
        return self._delete_idle_session(cleaned, store)

    def _delete_idle_session(self, cleaned: str, store: SessionStore) -> bool:
        deleted = store.delete(cleaned, exact=True)
        self._thread_histories.pop(cleaned, None)
        self._thread_surfaces.pop(cleaned, None)
        self._thread_queues.pop(cleaned, None)
        self._thread_status.pop(cleaned, None)
        self._thread_live_events.pop(cleaned, None)
        self._thread_pending_interrupts.pop(cleaned, None)
        self._thread_interrupt_ended_at.pop(cleaned, None)
        self._thread_pending_ask.pop(cleaned, None)
        self._thread_worktrees.pop(cleaned, None)
        self._a2ui_stores.pop(cleaned, None)
        if deleted:
            self._record_journal_event(
                "",
                CustomEvent(name=SESSION_DELETED_EVENT_NAME, value={"sessionId": cleaned}),
            )
        if deleted and cleaned == self._thread_id:
            self.reset()
        return deleted

    async def delete_session_async(self, session_id: str) -> bool:
        meta = self.owned_session(session_id)
        if meta is None:
            return False
        lock = self._lock_for_thread(session_id)
        if lock.locked() or self._is_thread_running(session_id) or session_id in self._detached_run_tasks:
            raise ValueError("Cannot delete a session while a turn is actively running.")
        async with lock:
            location = self.context_location(session_id) if self.is_chats_worker and meta.thread_workspace_dir else None
            if location is not None:
                from ara.core.context_store import _remove_readonly

                await anyio.to_thread.run_sync(_remove_readonly, location.workspace)
                await anyio.to_thread.run_sync(_remove_readonly, location.layout.state_dir)
                for key in tuple(self._profile_cache):
                    if key[2] == str(location.layout.state_dir):
                        del self._profile_cache[key]
            lock_path = self._session_run_lock_path(session_id)
            if lock_path is not None:
                try:
                    lock_path.unlink(missing_ok=True)
                except OSError:
                    pass
            return self._delete_idle_session(session_id, self._session_store or SessionStore())

    def list_turns(self, thread_id: str | None = None) -> list[TurnNode]:
        """List user prompt turns for `/tree` navigation and turn-level forking."""
        tid = thread_id or self._thread_id
        msgs = self._get_canonical_history(tid)
        if msgs is None and tid == self._thread_id:
            msgs = list(self.message_history)
        return list_user_turns(msgs or ())

    def fork_session(
        self,
        *,
        source_session_id: str | None = None,
        title: str | None = None,
        turn_index: int | None = None,
        mutate_runtime: bool = True,
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        """Branch the active (or specified persisted) conversation into a brand-new session ID."""
        if mutate_runtime and self._is_thread_running(self._thread_id):
            raise RuntimeError("Cannot fork while a turn is active.")

        store = self._session_store or SessionStore()
        existing_title = ""
        meta = None
        parent_id: str | None = None
        if source_session_id is not None:
            # Explicit source IDs MUST load strictly; never fall back to shared runtime history.
            meta, messages = store.load(source_session_id)
            existing_title = meta.title
            parent_id = meta.session_id
        else:
            parent_id = self._thread_id
            messages = list(self._thread_histories.get(self._thread_id) or self.message_history)
            if not messages:
                try:
                    meta, loaded = store.load(self._thread_id)
                    existing_title = meta.title
                    messages = loaded
                except FileNotFoundError:
                    messages = []
            else:
                try:
                    meta, _ = store.load(self._thread_id)
                    existing_title = meta.title
                except Exception:
                    pass

        if not messages:
            raise ValueError("Cannot fork an empty session.")

        if turn_index is not None:
            messages = slice_messages_through_turn(messages, turn_index)
            surfaces = ThreadSurfaceStore.from_history(messages)
        else:
            assert parent_id is not None
            checkpoint = store.load_model_surfaces(parent_id)
            surfaces = (
                ThreadSurfaceStore.from_checkpoint(checkpoint)
                if checkpoint is not None else ThreadSurfaceStore.from_history(messages)
            )

        new_id = str(uuid4())
        fork_title = title.strip() if title and title.strip() else None
        if fork_title is None and existing_title:
            fork_title = (
                existing_title
                if existing_title.endswith("(fork)")
                else f"{existing_title} (fork)"
            )
        chat_dir = None
        if self.is_chats_worker:
            from ara.core.context_store import _remove_readonly, allocate_chat, copy_chat_context

            target = allocate_chat(new_id)
            try:
                if meta is not None and meta.thread_workspace_dir:
                    copy_chat_context(self.context_location(meta.session_id), target)
            except BaseException:
                _remove_readonly(target.workspace)
                _remove_readonly(target.layout.state_dir)
                raise
            chat_dir = str(target.workspace)
        summary = store.save(
            session_id=new_id,
            workspace_dir=self.workspace_dir,
            agent_name=meta.agent_name if meta else self._default_profile.name,
            project_id="scratch" if self.is_chats_worker else None,
            thread_workspace_dir=chat_dir,
            model=self._model_label,
            reasoning_effort=self._reasoning_effort,
            messages=messages,
            title=fork_title,
            parent_session_id=parent_id,
            parent_turn_index=turn_index,
            model_surfaces=surfaces.model_checkpoint(),
        )
        self._a2ui_stores[summary.session_id] = surfaces
        self._thread_histories[summary.session_id] = list(messages)
        if parent_id is not None:
            src_surfaces = self.get_surface_state(parent_id)
            forked_surfaces = src_surfaces.fork_for_thread(
                summary.session_id,
                turn_index=turn_index,
            )
            self._thread_surfaces[summary.session_id] = forked_surfaces
            if forked_surfaces.surfaces or forked_surfaces.canvas_rev > 0:
                store.save_surfaces(forked_surfaces)
        if mutate_runtime:
            self._thread_id = summary.session_id
            self.message_history = list(messages)
        return summary, self._snapshot_with_surfaces(summary.session_id, messages)

    def snapshot_event(self) -> MessagesSnapshotEvent:
        """Build an AG-UI 1.0 `MessagesSnapshotEvent` for the current history."""
        return self._snapshot_with_surfaces(self._thread_id, self.message_history)

    def resume_session(
        self, session_id: str, *, restore_model: bool = True
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        """Load a persisted session by ID (or prefix) into this runtime."""
        store = self._session_store or SessionStore()
        summary, messages = store.load(session_id)
        self._thread_id = summary.session_id
        self.message_history = list(messages)
        self._thread_histories[summary.session_id] = list(messages)
        if summary.worktree_path and summary.branch and Path(summary.worktree_path).is_dir():
            self._thread_worktrees[summary.session_id] = (
                Path(summary.worktree_path),
                summary.branch,
            )
        if (
            restore_model
            and summary.model
            and ":" in summary.model
            and not summary.model.startswith(("function:", "test:", "remote:"))
        ):
            try:
                self.set_model(summary.model)
            except Exception:
                # Keep current model if saved model's provider/extra isn't available now.
                pass
        if restore_model and summary.reasoning_effort is not None:
            try:
                self.set_reasoning_effort(summary.reasoning_effort)
            except ValueError:
                pass
        return summary, self._snapshot_with_surfaces(summary.session_id, messages)

    def _find_compaction_strategy(self, *, agent: Agent[Any, Any] | None = None) -> Any:
        """Find the agent's configured compaction strategy, or fall back to `SummarizingCompaction`."""
        from pydantic_ai_harness.compaction import (
            CompactOnRequest,
            FallbackCompaction,
            SummarizingCompaction,
        )

        root_cap = getattr(agent or self._agent, "root_capability", None)
        caps = getattr(root_cap, "capabilities", None) or ()
        for cap in caps:
            if isinstance(cap, CompactOnRequest):
                return cap.strategy
        for cap in caps:
            if isinstance(cap, FallbackCompaction):
                return cap
        for cap in caps:
            if callable(getattr(cap, "compact", None)):
                return cap
        return SummarizingCompaction(keep_messages=8)

    async def compact_thread(
        self,
        thread_id: str | None = None,
        *,
        focus: str | None = None,
    ) -> tuple[CompactResult, MessagesSnapshotEvent]:
        """Manually compact an idle thread's conversation history (`/compact [focus]`)."""
        tid = thread_id or self._thread_id
        lock = self._lock_for_thread(tid)
        if lock.locked() or tid in self._detached_run_tasks:
            raise RuntimeError("Cannot compact a thread while a turn is actively running.")
        async with lock:
            await self._reconcile_thread_locked(tid)
            return await self._compact_thread_locked(tid, focus=focus)

    async def _compact_thread_locked(
        self, tid: str, *, focus: str | None,
    ) -> tuple[CompactResult, MessagesSnapshotEvent]:
        from pydantic_ai_harness.compaction import compact_now, estimate_context_tokens

        msgs = self._get_canonical_history(tid)
        if msgs is None and tid == self._thread_id:
            msgs = list(self.message_history)
        if not msgs:
            raise ValueError("Cannot compact an empty session.")

        before_count = len(msgs)
        before_tokens = estimate_context_tokens(msgs)
        profile = self._resolve_thread_profile(tid)
        strategy = self._find_compaction_strategy(agent=profile.agent)
        effective_model: Model | str = (
            self._model_override
            if self._model_override is not None
            else (profile.agent.model if profile.agent.model is not None else self._model_label)
        )
        compacted = await compact_now(
            strategy,
            list(msgs),
            model=effective_model,
            focus=focus.strip() if focus and focus.strip() else None,
            conversation_id=tid,
        )
        after_count = len(compacted)
        after_tokens = estimate_context_tokens(compacted)
        changed = compacted != msgs
        self._thread_histories[tid] = list(compacted)
        if tid == self._thread_id:
            self.message_history = list(compacted)
        if changed:
            turns = list_user_turns(compacted)
            rebase_idx = max(0, len(turns) - 1) if turns else 0
            async with self._surface_lock(tid):
                cur_s = self.get_surface_state(tid, create_cache=False)
                if cur_s.surfaces or cur_s.turn_checkpoints or cur_s.canvas_rev > 0:
                    rebased = cur_s.clear_turn_checkpoints(rebase_turn_index=rebase_idx)
                    await self._commit_surface_state(tid, rebased)
        await asyncio.to_thread(self.save_session, messages=compacted, thread_id=tid, agent_name=profile.name)
        result = CompactResult(
            thread_id=tid,
            before_messages=before_count,
            after_messages=after_count,
            before_tokens=before_tokens,
            after_tokens=after_tokens,
            compacted=changed,
        )
        return result, self._snapshot_with_surfaces(tid, compacted)

    def export_thread(
        self,
        thread_id: str | None = None,
        *,
        fmt: Literal["html", "jsonl"] = "html",
    ) -> tuple[str, str, str]:
        """Export a session as self-contained HTML or raw JSONL `(content, media_type, filename)`."""
        tid = thread_id or self._thread_id
        store = self._session_store or SessionStore()
        try:
            summary, messages = store.load(tid)
        except FileNotFoundError:
            msgs = self._thread_histories.get(tid) or (
                self.message_history if tid == self._thread_id else []
            )
            if not msgs:
                raise
            summary = SessionSummary(
                session_id=tid,
                title=f"Session {tid[:8]}",
                workspace_dir=str(self.workspace_dir),
                agent_name=self.agent_name,
                model=self._model_label,
                reasoning_effort=self._reasoning_effort,
                message_count=len(msgs),
            )
            messages = list(msgs)

        safe_id = summary.session_id[:12]
        if fmt == "jsonl":
            path = store._path_for(summary.session_id)
            if path.is_file():
                raw = path.read_text(encoding="utf-8")
            else:
                from pydantic_ai.messages import ModelMessagesTypeAdapter
                from pydantic_core import to_json

                meta_line = to_json({"type": "meta", "summary": summary.model_dump(mode="json")}).decode("utf-8")
                msgs_line = to_json(
                    {"type": "messages", "messages": ModelMessagesTypeAdapter.dump_python(messages, mode="json")}
                ).decode("utf-8")
                raw = f"{meta_line}\n{msgs_line}\n"
            return raw, "application/x-ndjson; charset=utf-8", f"ara-{safe_id}.jsonl"

        html_doc = export_session_html(summary, messages)
        return html_doc, "text/html; charset=utf-8", f"ara-{safe_id}.html"

    async def create_thread_worktree(
        self,
        thread_id: str,
        *,
        branch: str | None = None,
    ) -> WorktreeInfo:
        """Create an isolated git worktree for `thread_id` under `~/.config/ara/worktrees/`."""
        if self.project_mode != "code":
            raise ValueError("Git worktrees are only supported in code projects.")
        if self._is_thread_running(thread_id):
            raise RuntimeError("Cannot switch worktree while a turn is actively running.")
        existing = self._thread_worktrees.get(thread_id)
        if existing and existing[0].is_dir():
            return WorktreeInfo(
                thread_id=thread_id,
                worktree_path=str(existing[0]),
                branch=existing[1],
            )
        from ara.settings import user_config_dir

        short_id = thread_id[:8]
        target_branch = (branch or f"ara/{short_id}").strip()
        repo_slug = self.workspace_dir.name or "repo"
        wt_root = user_config_dir() / "worktrees"
        wt_root.mkdir(parents=True, exist_ok=True)
        wt_path = (wt_root / f"{repo_slug}-{short_id}").resolve()

        proc = await asyncio.create_subprocess_exec(
            "git",
            "-C",
            str(self.workspace_dir),
            "worktree",
            "add",
            "-b",
            target_branch,
            str(wt_path),
            "HEAD",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _out, err = await proc.communicate()
        if proc.returncode != 0:
            # Retry attaching an existing branch if `-b` collided.
            proc2 = await asyncio.create_subprocess_exec(
                "git",
                "-C",
                str(self.workspace_dir),
                "worktree",
                "add",
                str(wt_path),
                target_branch,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _out2, err2 = await proc2.communicate()
            if proc2.returncode != 0:
                detail = (err2 or err).decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Failed to create git worktree: {detail}")

        self._thread_worktrees[thread_id] = (wt_path, target_branch)
        if self._session_store is not None:
            try:
                self._session_store.update_meta(
                    thread_id,
                    worktree_path=str(wt_path),
                    branch=target_branch,
                    exact=True,
                )
            except FileNotFoundError:
                pass
        return WorktreeInfo(
            thread_id=thread_id,
            worktree_path=str(wt_path),
            branch=target_branch,
        )

    def get_thread_snapshot(self, thread_id: str) -> dict[str, Any]:
        """Return full non-mutating state for rehydrating `thread_id` (committed + live stream)."""
        summary: SessionSummary | None = None
        messages: list[ModelMessage] = []
        cached = self._thread_histories.get(thread_id)
        store = self._session_store or SessionStore()
        try:
            if cached is not None:
                loaded_meta = store.load_meta(thread_id)
                summary = loaded_meta
                messages = list(cached)
            else:
                loaded_meta, loaded_msgs = store.load(thread_id)
                summary = loaded_meta
                messages = loaded_msgs
                self._thread_histories[thread_id] = list(messages)
            if loaded_meta.worktree_path and loaded_meta.branch and Path(loaded_meta.worktree_path).is_dir():
                self._thread_worktrees.setdefault(
                    thread_id, (Path(loaded_meta.worktree_path), loaded_meta.branch)
                )
        except FileNotFoundError:
            if cached is not None:
                messages = list(cached)
            elif thread_id == self._thread_id and self.message_history:
                messages = list(self.message_history)

        snapshot_event = self._snapshot_with_surfaces(thread_id, messages)

        wt = self._thread_worktrees.get(thread_id)
        return {
            "threadId": thread_id,
            "runtimeId": self._runtime_id,
            "status": self.thread_status(thread_id),
            "activeRunId": self._thread_active_runs.get(thread_id),
            "lastSeq": self._next_seq,
            "summary": summary.model_dump(mode="json") if summary is not None else None,
            "snapshot": snapshot_event.model_dump(mode="json", by_alias=True),
            "surfaces": self.get_surface_state(thread_id).to_client_projection(),
            "liveEvents": list(self._thread_live_events.get(thread_id, ())),
            "pendingInterrupts": list(self._thread_pending_interrupts.get(thread_id, ())),
            "pendingAskUser": self._thread_pending_ask.get(thread_id),
            "queue": [q.model_dump(mode="json") for q in self.list_queue(thread_id)],
            "model": (summary.model if summary and summary.model else self._model_label),
            "modelDisplayName": format_model_display_name(
                summary.model if summary and summary.model else self._model_label
            ),
            "reasoningEffort": (
                summary.reasoning_effort
                if summary and summary.reasoning_effort is not None
                else self._reasoning_effort
            ),
            "permissionMode": self._permission_mode,
            "contextWindow": self._context_window,
            "worktreePath": str(wt[0]) if wt else (summary.worktree_path if summary else None),
            "branch": wt[1] if wt else (summary.branch if summary else None),
        }

    def verify_and_consume_client_run(self, run_id: str, thread_id: str, trace_id: str) -> bool:
        recorded = self._client_perf_runs.get(run_id)
        if recorded is None or recorded[0] != thread_id:
            return False
        if recorded[1] is not None and recorded[1] != trace_id:
            return False
        del self._client_perf_runs[run_id]
        return True

    def start_thread_run(
        self,
        thread_id: str,
        *,
        prompt: str | None = None,
        content: Sequence[InputContent] | None = None,
        run_id: str | None = None,
        message_id: str | None = None,
        resume: Sequence[ResumeEntry] | None = None,
        a2ui_action: dict[str, Any] | None = None,
        run_input: RunAgentInput | None = None,
        model: str | None = None,
        agent: str | None = None,
        reasoning_effort: str | None = None,
        permission_mode: PermissionMode | None = None,
        queue_mode: Literal["steer", "followUp"] | None = None,
    ) -> dict[str, Any]:
        """Launch a server-owned detached run for `thread_id` (survives client disconnect)."""
        if self._draining:
            raise RuntimeError("Worker is draining.")
        if run_id is not None:
            response = self._detached_run_responses.get(thread_id)
            if response is not None and response["runId"] == run_id:
                return dict(response)
            if self._thread_active_runs.get(thread_id) == run_id:
                return {
                    "threadId": thread_id, "runId": run_id, "seq": self._next_seq,
                    "status": "running", "queued": False,
                }
        user_payload: UserMessageContent | None = (
            list(content) if content is not None else prompt
        )
        if self._is_thread_running(thread_id) or (
            thread_id in self._detached_run_tasks
            and not self._detached_run_tasks[thread_id].done()
        ):
            if content_has_payload(user_payload) and queue_mode in ("steer", "followUp"):
                entry = self.enqueue_prompt(
                    thread_id,
                    prompt or "",
                    kind=queue_mode,
                    content=list(content) if content is not None else None,
                )
                return {
                    "threadId": thread_id,
                    "queued": True,
                    "entry": entry.model_dump(mode="json", by_alias=True),
                    "status": self.thread_status(thread_id),
                }
            raise RuntimeError(f"Thread {thread_id} already has an active run.")

        run_id = run_input.run_id if run_input is not None else (run_id or str(uuid4()))
        ara_props: dict[str, Any] = {}
        if agent:
            ara_props["agent"] = agent
        if model:
            ara_props["model"] = model
        if reasoning_effort is not None:
            ara_props["reasoningEffort"] = reasoning_effort
        if permission_mode is not None:
            ara_props["permissionMode"] = permission_mode

        if run_input is not None:
            initial_input = run_input
        else:
            resolved_payload = (
                materialize_non_native_parts(user_payload, thread_id=thread_id)
                if user_payload is not None
                else None
            )
            msgs = (
                [
                    UserMessage(
                        id=message_id or f"user-{uuid4().hex[:10]}",
                        role="user",
                        content=resolved_payload,
                    )
                ]
                if resolved_payload is not None
                else []
            )
            fwd_props: dict[str, Any] = {}
            if ara_props:
                fwd_props["ara"] = ara_props
            if a2ui_action is not None:
                fwd_props["a2uiAction"] = dict(a2ui_action)
            initial_input = RunAgentInput(
                thread_id=thread_id,
                run_id=run_id,
                protocol_version="1.0",
                state={},
                messages=msgs,
                tools=[],
                context=[],
                forwarded_props=fwd_props,
                resume=list(resume) if resume else None,
            )

        async def _driver() -> None:
            current_input: RunAgentInput | None = initial_input
            try:
                while current_input is not None:
                    saw_error = False
                    saw_cancelled = False
                    saw_interrupt = False
                    trace_context = nullcontext() if current_input is initial_input else root_trace_context()
                    with trace_context:
                        async with aclosing(self.stream_run(run_input=current_input)) as events:
                            async for ev in events:
                                if isinstance(ev, RunErrorEvent):
                                    saw_error = True
                                elif isinstance(ev, RunFinishedEvent):
                                    if isinstance(ev.outcome, RunFinishedCancelledOutcome):
                                        saw_cancelled = True
                                    elif isinstance(ev.outcome, RunFinishedInterruptOutcome):
                                        saw_interrupt = True
                    if saw_error or saw_cancelled or saw_interrupt:
                        break
                    next_item = self._pop_next_queued_prompt(thread_id)
                    if next_item is None:
                        break
                    next_run_id = str(uuid4())
                    next_content: UserMessageContent = (
                        materialize_non_native_parts(next_item.content, thread_id=thread_id)
                        if next_item.content
                        else next_item.text
                    )
                    current_input = RunAgentInput(
                        thread_id=thread_id,
                        run_id=next_run_id,
                        protocol_version="1.0",
                        state={},
                        messages=[
                            UserMessage(
                                id=f"user-{next_item.id}",
                                role="user",
                                content=next_content,
                            )
                        ],
                        tools=[],
                        context=[],
                        forwarded_props={"ara": ara_props} if ara_props else {},
                        resume=None,
                    )
            finally:
                if self._detached_run_tasks.get(thread_id) is asyncio.current_task():
                    self._detached_run_tasks.pop(thread_id, None)
                    self._detached_run_responses.pop(thread_id, None)

        task = asyncio.create_task(_driver(), name=f"ara-detached-{thread_id[:8]}")
        self._detached_run_tasks[thread_id] = task
        response = {
            "threadId": thread_id,
            "runId": run_id,
            "seq": self._next_seq,
            "status": "running",
            "queued": False,
        }
        self._detached_run_responses[thread_id] = response
        return dict(response)

    def resume_latest(
        self, *, all_workspaces: bool = False, restore_model: bool = True
    ) -> tuple[SessionSummary, MessagesSnapshotEvent] | None:
        """Load the most recent session for this workspace (used by `ara -c`)."""
        store = self._session_store or SessionStore()
        latest = store.latest(workspace_dir=None if all_workspaces else self.workspace_dir)
        if latest is None:
            return None
        return self.resume_session(latest.session_id, restore_model=restore_model)

    async def discover_models(self) -> list[ModelChoice]:
        """Discover selectable models for `/model` pickers and `GET /models`."""
        return await discover_available_models(active_model=self._model_label)

    def status_chips(self) -> list[StatusChip]:
        return self.plugins.status_chips()

    def status_snapshot_event(self) -> ActivitySnapshotEvent:
        return ActivitySnapshotEvent(
            message_id=STATUS_MESSAGE_ID,
            activity_type=STATUS_ACTIVITY_TYPE,
            content={"chips": [c.model_dump(mode="json") for c in self.status_chips()]},
            replace=True,
        )

    @staticmethod
    def resolve_command(raw: str) -> tuple[str, str]:
        parts = raw.strip().split(maxsplit=1)
        if not parts or parts[0] == "/":
            return "", ""
        return "/" + parts[0].removeprefix("/").lower(), parts[1] if len(parts) > 1 else ""

    def commands(self) -> dict[str, SlashCommand]:
        return self.plugins.commands()

    def list_commands(self) -> list[CommandSpec]:
        return self.plugins.command_specs()

    async def _perf_command(self, host: Host[Any], arg: str) -> None:
        from ara.perf_summary import PerfQuery, from_sample, summarize

        sub = arg.strip().lower()
        if sub not in ("", "slow"):
            await host.notify("Usage: /perf [slow]")
            return

        snapshot = self.perf.snapshot()
        status = telemetry_status()
        summary = summarize(
            (from_sample(sample, service=status["service_name"]) for sample in self.perf.recent()),
            (), query=PerfQuery(), viewer_url=status["viewer_url"],
        )
        lines = [f"Recent measured turns: {summary.turns.count} · Active turns: {snapshot.active_turns}"]
        if not summary.turns.count:
            lines.append("No measured turns yet." if snapshot.enabled else "Local performance collection is disabled.")
        elif sub == "slow":
            for turn in summary.slowest:
                target = " / ".join(part for part in (turn.service, turn.agent, turn.model) if part)
                lines.append(
                    f"{turn.duration_ms:.1f} ms · {target} · run {turn.run_id or '—'} · thread {turn.thread_id or '—'}"
                )
                if turn.trace_url:
                    lines.append(turn.trace_url)
        else:
            lines.append("Outcomes: " + ", ".join(f"{key} {n}" for key, n in summary.turns.outcomes.items()))
            for key, label in (("duration_ms", "Duration"), ("ttft_ms", "TTFT")):
                data = summary.turns.metrics[key]
                p50 = "—" if data.p50 is None else f"{data.p50:.1f} ms"
                p95 = "—" if data.p95 is None else f"{data.p95:.1f} ms"
                lines.append(f"{label}: P50 {p50} · P95 {p95} (n={data.n})")
        if not snapshot.enabled:
            lines.append(
                "Set ARA_OTEL_PERF_LOCAL=true or [telemetry] perf_local=true and restart Ara "
                "to collect subsequent turns."
            )
        await host.notify("\n".join(lines))

    def describe_plugins(self) -> list[PluginSummary]:
        return self.plugins.summaries()

    def describe_plugin_errors(self) -> list[PluginLoadError]:
        return list(self.plugins.errors)

    def untrusted_workspace_items(self) -> tuple[bool, list[str]]:
        gen = self.plugins.current
        return gen.untrusted_workspace, list(gen.untrusted_items)

    def reset(self) -> None:
        self._thread_pending_interrupts.pop(self._thread_id, None)
        self._thread_interrupt_ended_at.pop(self._thread_id, None)
        self.message_history.clear()
        self._thread_id = str(uuid4())

    def is_active_run(self, thread_id: str, run_id: str) -> bool:
        return self._thread_active_runs.get(thread_id) == run_id

    def cancel(self, *, thread_id: str | None = None) -> None:
        if thread_id is not None:
            tok = self._active_tokens.get(thread_id)
            if tok is not None:
                tok.cancel()
            for req_id, (owner_tid, fut) in list(self._pending_ask_futures.items()):
                if owner_tid == thread_id:
                    if not fut.done():
                        fut.set_result(AskUserResponse(cancelled=True))
                    self._pending_ask_futures.pop(req_id, None)
            return

        for tok in list(self._active_tokens.values()):
            tok.cancel()
        for req_id, (_owner_tid, fut) in list(self._pending_ask_futures.items()):
            if not fut.done():
                fut.set_result(AskUserResponse(cancelled=True))
            self._pending_ask_futures.pop(req_id, None)

    def answer_ask_user(
        self,
        request_id: str,
        answers: dict[str, list[str]],
        custom_answers: dict[str, str] | None = None,
        *,
        cancelled: bool = False,
    ) -> bool:
        entry = self._pending_ask_futures.pop(request_id, None)
        if entry is None:
            return False
        _owner_tid, fut = entry
        if fut.done():
            return False
        if cancelled:
            fut.set_result(AskUserResponse(cancelled=True))
            return True
        custom = custom_answers or {}
        headers = list(dict.fromkeys([*answers.keys(), *custom.keys()]))
        response_answers = tuple(
            AskUserAnswer(
                header=header,
                selected=tuple(answers.get(header, ())),
                custom_answer=custom.get(header) or None,
            )
            for header in headers
        )
        fut.set_result(AskUserResponse(answers=response_answers))
        return True

    async def _answer_ask_user(
        self, request: AskUserRequest, *, thread_id: str | None = None
    ) -> AskUserResponse:
        prompt = AskUserPrompt(
            request_id=request.id,
            questions=[
                AskUserQuestion(
                    header=q.header,
                    question=q.question,
                    options=[
                        AskUserOption(label=opt.label, description=opt.description)
                        for opt in q.options
                    ],
                    multi_select=q.multi_select,
                )
                for q in request.questions
            ],
        )
        return await self._wait_for_answer(prompt, thread_id)

    async def _wait_for_answer(
        self, prompt: AskUserPrompt, thread_id: str | None
    ) -> AskUserResponse:
        if not self._enable_ask_user:
            return AskUserResponse(cancelled=True)
        fut: asyncio.Future[AskUserResponse] = asyncio.get_running_loop().create_future()
        self._pending_ask_futures[prompt.request_id] = (thread_id, fut)
        prompt_payload = prompt.model_dump(mode="json", exclude_unset=True)
        turn = self._perf.turn_for_thread(thread_id) if thread_id is not None else None
        end_wait = turn.begin_human_wait() if turn is not None else None

        def _emit_ask(ev: BaseEvent) -> None:
            stream = _ACTIVE_STREAM_VAR.get()
            if stream is not None and (stream[0] is None or thread_id == stream[0]):
                stream[1].put_nowait(ev)
                return
            self.publish_event(ev, thread_id=thread_id)

        try:
            if thread_id is not None:
                self._thread_pending_ask[thread_id] = prompt_payload
                self._set_thread_status(thread_id, self.thread_status(thread_id))
            ask_event = CustomEvent(
                name=ASK_USER_EVENT_NAME,
                value=prompt_payload,
            )
            if thread_id is not None:
                self._record_journal_event(thread_id, ask_event)
            _emit_ask(ask_event)
            return await asyncio.wait_for(fut, timeout=self._ask_user_timeout)
        except TimeoutError:
            return AskUserResponse(cancelled=True)
        finally:
            if end_wait is not None:
                end_wait()
            self._pending_ask_futures.pop(prompt.request_id, None)
            resolved = CustomEvent(
                name=ASK_USER_RESOLVED_EVENT_NAME, value={"request_id": prompt.request_id}
            )
            if thread_id is not None:
                if self._thread_pending_ask.get(thread_id) is prompt_payload:
                    self._thread_pending_ask.pop(thread_id)
                self._record_journal_event(thread_id, resolved)
                # Always restore status (including `"idle"` for idle-thread command/action asks).
                self._set_thread_status(thread_id, self.thread_status(thread_id))
            _emit_ask(resolved)

    async def _approve_nested_call(
        self, request: PermissionRequest, thread_id: str | None
    ) -> PermissionDecision:
        call = request.call
        question = AskUserQuestion(
            header="Approval",
            question=f"Approve {call.tool_name}({call.args_as_json_str()})?",
            options=[AskUserOption(label="Deny"), AskUserOption(label="Approve")],
        )
        response = await self._wait_for_answer(
            AskUserPrompt(request_id=str(uuid4()), approval_tool=call.tool_name, questions=[question]),
            thread_id,
        )
        answer = next((a for a in response.answers if a.header == question.header), None)
        return PermissionDecision(
            approved=bool(not response.cancelled and answer and answer.selected == ("Approve",)),
            reason=answer.custom_answer if answer else None,
        )

    async def _stream_handler_events(
        self,
        *,
        generation: PluginGeneration,
        thread_id: str | None,
        runner: Callable[[], Any],
        err_out: list[BaseException] | None = None,
    ) -> AsyncIterator[BaseEvent]:
        """Run a command or A2UI action handler in a child task, streaming AG-UI events live."""
        generation.acquire()
        queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()
        err_box = err_out if err_out is not None else []

        async def _worker() -> None:
            t_tok = set_thread_id_context(thread_id) if thread_id is not None else None
            s_tok = _ACTIVE_STREAM_VAR.set((thread_id, queue))
            try:
                with bind_active_hosts(generation.hosts_map()), active_surface_store(
                    self._surface_store(thread_id or self._thread_id)
                ):
                    outcome = runner()
                    if inspect.isawaitable(outcome):
                        await outcome
            except BaseException as exc:
                err_box.append(exc)
            finally:
                _ACTIVE_STREAM_VAR.reset(s_tok)
                if t_tok is not None:
                    reset_thread_id_context(t_tok)
                queue.put_nowait(None)

        task = asyncio.create_task(_worker(), name="ara-ext-handler")
        try:
            while (ev := await queue.get()) is not None:
                yield ev
            await task
            if err_box:
                exc = err_box[0]
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise exc
                err_ev = CustomEvent(
                    name=NOTICE_EVENT_NAME,
                    value={
                        "id": f"err-{uuid4().hex[:10]}",
                        "text": f"Extension error: {type(exc).__name__}: {exc}",
                        "level": "error",
                    },
                )
                if thread_id is not None:
                    self._record_journal_event(thread_id, err_ev)
                yield err_ev
            status_ev = self.status_snapshot_event()
            if thread_id is not None:
                self._record_journal_event(thread_id, status_ev)
            yield status_ev
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass
            with anyio.CancelScope(shield=True):
                generation.release()

    async def execute_command(
        self, raw: str, *, thread_id: str | None = None
    ) -> AsyncIterator[BaseEvent]:
        """Execute a core extension command or prompt template, streaming AG-UI events live."""
        await self.start()
        cmd_name, arg = self.resolve_command(raw)
        gen = self.plugins.current
        cmds = gen.commands()
        if cmd_name not in cmds:
            raise KeyError(cmd_name)

        cmd = cmds[cmd_name]
        owner = gen.get(cmd.extension_name) if cmd.extension_name else None
        if owner is None or owner.host is None:
            owner = gen.get("ara")
        if owner is None or owner.host is None:
            raise KeyError(cmd_name)
        host = owner.host
        target_tid = thread_id or self._thread_id

        async for ev in self._stream_handler_events(
            generation=gen,
            thread_id=target_tid,
            runner=lambda: cmd.handler(host, arg),
        ):
            yield ev

    def verify_action(
        self,
        surface_ref: str,
        action_name: str,
        *,
        source_component_id: str | None = None,
        thread_id: str | None = None,
    ) -> tuple[PluginGeneration, LoadedExtension, Any, SurfaceRecord, str]:
        """Validate thread/instance/generation/component ownership for an extension A2UI action."""
        if self._closed:
            raise LookupError("The runtime has closed.")
        target_tid = thread_id or self._thread_id
        state = self.get_surface_state(target_tid, create_cache=False)
        rec = state.get_active(surface_ref)
        if rec is None:
            if ":" not in surface_ref and not surface_ref.startswith("sf_"):
                raise ValueError("Direct A2UI actions require a plugin-owned '<plugin>:<local>' surfaceId.")
            raise LookupError(f"Surface {surface_ref!r} is stale or not found on this thread.")
        if rec.owner_kind != "extension" or ":" not in rec.surface_id:
            raise ValueError("Direct A2UI actions require a plugin-owned '<plugin>:<local>' surfaceId.")
        if rec.stale or rec.extension_binding is None:
            raise LookupError(f"Surface {rec.surface_id!r} has expired; re-run its command to refresh.")
        plugin_name, _local_id = rec.surface_id.split(":", 1)
        binding = rec.extension_binding
        gen = self.plugins.current
        if binding.runtime_id != self._runtime_id:
            raise LookupError(f"Surface {rec.surface_id!r} is stale (issued by an older generation).")
        if not source_component_id or binding.button_actions.get(source_component_id) != action_name:
            raise LookupError(
                f"Action {action_name!r} from component {source_component_id!r} does not match "
                f"active surface {rec.surface_id!r}."
            )
        resolved = gen.resolve_action(plugin_name, action_name)
        if resolved is None:
            raise LookupError(f"Action {action_name!r} is not registered on extension {plugin_name!r}.")
        loaded, handler = resolved
        if loaded.instance_uid != binding.ext_instance_uid:
            raise LookupError(f"Surface {rec.surface_id!r} belongs to a reloaded extension instance.")
        if loaded.host is None or not loaded.started:
            raise LookupError(f"Extension {plugin_name!r} has no active host.")
        return gen, loaded, handler, rec, target_tid

    validate_extension_action = verify_action

    async def dispatch_action(
        self,
        surface_id: str,
        action_name: str,
        *,
        source_component_id: str = "root",
        timestamp: str | None = None,
        context: dict[str, Any] | None = None,
        user_message: str | None = None,
        thread_id: str | None = None,
    ) -> AsyncIterator[BaseEvent]:
        """Directly dispatch a canonical A2UI v1.0 action for a plugin-owned `plugin:local` surface (0 LLM tokens).

        Accepts either an immutable `instance_id` or an active logical `plugin:local` `surface_id`.
        """
        await self.start()
        target_tid = thread_id or self._thread_id
        gen, loaded, handler, rec, target_tid = self.verify_action(
            surface_id,
            action_name,
            source_component_id=source_component_id,
            thread_id=target_tid,
        )
        event_kwargs: dict[str, Any] = {
            "name": action_name,
            "surface_id": rec.surface_id,
            "source_component_id": source_component_id,
            "context": dict(context or {}),
            "user_message": user_message,
            "thread_id": target_tid,
        }
        if timestamp is not None:
            event_kwargs["timestamp"] = timestamp
        event = ActionEvent(**event_kwargs)

        errors: list[BaseException] = []
        async for ev in self._stream_handler_events(
            generation=gen,
            thread_id=target_tid,
            runner=lambda: handler(loaded.host, event),
            err_out=errors,
        ):
            yield ev

        # Record non-mutating interaction status on the surface (if still active).
        async with self._surface_lock(target_tid):
            state = self.get_surface_state(target_tid)
            next_state, commit = state.record_interaction(
                instance_id=rec.instance_id,
                action_id=action_name,
                label=(user_message or action_name),
                status="failed" if errors else "completed",
            )
            commit_ev = None
            if commit is not None:
                commit_ev = await self._commit_surface_state(target_tid, next_state, commit, via_active_stream=False)
        if commit_ev is not None:
            yield commit_ev

    async def dispatch_model_surface_action(
        self,
        thread_id: str,
        surface_ref: str,
        action_id: str,
        *,
        label: str = "",
        payload: dict[str, Any] | None = None,
        data_model: dict[str, Any] | None = None,
        start_run: bool = True,
        source_component_id: str = "root",
        timestamp: str | None = None,
        surface_id: str | None = None,
        confirmed: bool = False,
        model: str | None = None,
        reasoning_effort: str | None = None,
        permission_mode: PermissionMode | None = None,
    ) -> dict[str, Any]:
        """Handle a user action on a model-authored inline or Canvas surface (idle or mid-run).

        Supports three execution modes:
        1. **Code only:** When the surface defines `handler_code` and `handle_action(...)` returns
           a dict without `prompt`, updates are committed directly with zero LLM tokens.
        2. **Code + prompt:** When `handle_action(...)` returns state/component updates AND a
           `prompt`, updates are committed first and then an agent turn/steer is launched with the
           computed prompt.
        3. **Prompt only:** When no `handler_code` is attached or `handle_action(...)` returns
           `None`, launches (or steers) an agent turn with the surface action payload.
        """
        if not action_id or len(action_id) > 128 or len(source_component_id) > 128 or len(label) > 256:
            raise ValueError("Surface action ID, component ID, or label is too long or missing.")
        if len(to_json(payload)) > 16_384:
            raise ValueError("Surface action payload exceeds 16 KiB.")
        if data_model is not None and len(to_json(data_model)) > 65_536:
            raise ValueError("Surface action dataModel exceeds 64 KiB.")
        rec_handler_code: str | None = None
        rec_data_model: dict[str, Any] = {}
        has_tool_binding = False
        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id)
            rec = state.get_active(surface_ref)
            if rec is None:
                raise LookupError(f"Surface {surface_ref!r} is no longer active.")
            if rec.owner_kind != "model":
                raise ValueError("Model surface action cannot target an extension-owned surface.")
            if surface_id is not None and surface_id != rec.surface_id:
                raise ValueError("Surface ID does not match the active surface.")
            if isinstance(rec.payload, A2UIPayload):
                component_id = source_component_id.split(":", 1)[0]
                if extract_button_actions(rec.payload.components).get(component_id) != action_id:
                    raise ValueError("Surface action does not match a rendered button.")
                rec_handler_code = rec.payload.handler_code
                rec_data_model = dict(rec.payload.data_model)
                has_tool_binding = action_id in rec.payload.tool_bindings
            rec_instance_id = rec.instance_id
            rec_surface_id = rec.surface_id
            rec_title = rec.payload.title or rec.surface_id
            rec_placement = rec.placement

        effective_label = label or action_id
        if has_tool_binding:
            return await self._canvas_bindings.execute_human_binding(
                thread_id=thread_id,
                instance_id=rec_instance_id,
                action_id=action_id,
                source_component_id=source_component_id,
                label=effective_label,
                event_context=payload,
                client_data_model=data_model,
                confirmed=confirmed,
            )
        handler_prompt: str | None = None
        handler_message: str | None = None
        inline_data_model: dict[str, Any] | None = None
        handler_mutated = False

        if rec_handler_code:
            from ara.core.surface_runtime import SurfaceHandlerError

            handler_state = data_model if isinstance(data_model, dict) else rec_data_model
            try:
                outcome = await self._surface_handler_runner.execute(
                    rec_handler_code,
                    action=action_id,
                    state=handler_state,
                    context=dict(payload or {}),
                )
            except SurfaceHandlerError as exc:
                async with self._surface_lock(thread_id):
                    cur_state = self.get_surface_state(thread_id)
                    next_state, commit = cur_state.record_interaction(
                        instance_id=rec_instance_id,
                        action_id=action_id,
                        label=effective_label,
                        status="failed",
                    )
                    if commit is not None and next_state is not cur_state:
                        await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
                raise ValueError(str(exc)) from exc

            if outcome.handled:
                handler_message = outcome.message
                if outcome.has_state_mutation:
                    if rec_placement == "canvas":
                        async with self._surface_lock(thread_id):
                            cur_state = self.get_surface_state(thread_id)
                            active_rec = cur_state.get_active(rec_instance_id)
                            if active_rec is None or active_rec.placement != "canvas":
                                raise LookupError(f"Surface {rec_instance_id!r} is no longer on Canvas.")
                            try:
                                next_state, commit, _ = cur_state.update_surface(
                                    surface_ref=rec_instance_id,
                                    actor="user",
                                    components=outcome.components,
                                    remove_component_ids=outcome.remove_component_ids,
                                    data_model=outcome.data_model,
                                    title=outcome.title,
                                )
                            except CanvasError as exc:
                                raise ValueError(exc.message) from exc
                            await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
                            handler_mutated = True
                    elif outcome.data_model is not None:
                        # Preserve strict server-side inline immutability; return local update to client.
                        inline_data_model = outcome.data_model

                if outcome.prompt is None:
                    if not handler_mutated:
                        async with self._surface_lock(thread_id):
                            cur_state = self.get_surface_state(thread_id)
                            next_state, commit = cur_state.record_interaction(
                                instance_id=rec_instance_id,
                                action_id=action_id,
                                label=effective_label,
                                status="completed",
                            )
                            if commit is not None and next_state is not cur_state:
                                await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
                    code_result: dict[str, Any] = {
                        "ok": True,
                        "mode": "code",
                        "instanceId": rec_instance_id,
                    }
                    if handler_message:
                        code_result["message"] = handler_message
                    if inline_data_model is not None:
                        code_result["dataModel"] = inline_data_model
                    return code_result

                handler_prompt = outcome.prompt

        currently_running = self._is_thread_running(thread_id) or (
            thread_id in self._detached_run_tasks
            and not self._detached_run_tasks[thread_id].done()
        )
        metadata = {
            "title": rec_title,
            "label": effective_label,
            "actionId": action_id,
            "surfaceId": rec_surface_id,
            "instanceId": rec_instance_id,
            "sourceComponentId": source_component_id,
            "timestamp": timestamp,
            "mode": "steer" if currently_running else "turn",
            **({"codeHandled": True} if handler_prompt is not None else {}),
        }
        prompt_text = encode_surface_action_prompt(
            metadata,
            details={**metadata, "placement": rec_placement, "payload": payload},
            handler_prompt=handler_prompt,
            handler_mutated=handler_mutated,
        )

        result: dict[str, Any]
        if start_run:
            started = self.start_thread_run(
                thread_id, prompt=prompt_text, queue_mode="steer",
                model=model, reasoning_effort=reasoning_effort, permission_mode=permission_mode,
            )
            if started.get("queued"):
                mode = "code+prompt" if handler_prompt is not None else "steer"
                entry = started.get("entry") or {}
                result = {
                    "ok": True,
                    "mode": mode,
                    "entryId": entry.get("id"),
                    "instanceId": rec_instance_id,
                }
            else:
                mode = "code+prompt" if handler_prompt is not None else "turn"
                result = {
                    "ok": True,
                    "mode": mode,
                    "runId": started.get("runId"),
                    "instanceId": rec_instance_id,
                }
        else:
            if currently_running:
                queued = self.enqueue_prompt(thread_id, prompt_text, kind="steer")
                mode = "code+prompt" if handler_prompt is not None else "steer"
                result = {
                    "ok": True,
                    "mode": mode,
                    "entryId": queued.id,
                    "instanceId": rec_instance_id,
                }
            else:
                mode = "code+prompt" if handler_prompt is not None else "turn"
                result = {
                    "ok": True,
                    "mode": mode,
                    "prompt": prompt_text,
                    "instanceId": rec_instance_id,
                }

        if handler_message:
            result["message"] = handler_message
        if inline_data_model is not None:
            result["dataModel"] = inline_data_model

        async with self._surface_lock(thread_id):
            state = self.get_surface_state(thread_id)
            next_state, commit = state.record_interaction(
                instance_id=rec_instance_id,
                action_id=action_id,
                label=effective_label,
                status="queued" if currently_running else "sent",
            )
            if commit is not None:
                if next_state is not state:
                    await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)

        return result

    def list_workspace_files(self, *, query: str | None = None, limit: int = 200, thread_id: str | None = None) -> list[str]:
        """List workspace-relative file paths for `@file` autocomplete (strictly inside `workspace_dir`)."""
        ignored = {
            ".git",
            ".venv",
            "node_modules",
            "__pycache__",
            ".pytest_cache",
            ".mypy_cache",
            "dist",
            "build",
        }
        needle = (query or "").strip().lower()
        capped = max(1, min(limit, 500))
        results: list[str] = []
        root = self.workspace_for(thread_id)
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames if d not in ignored and not d.startswith(".")
            )
            for fname in sorted(filenames):
                if fname.startswith(".") or Path(dirpath, fname).is_symlink():
                    continue
                rel = Path(dirpath, fname).relative_to(root).as_posix()
                if needle and needle not in rel.lower():
                    continue
                results.append(rel)
                if len(results) >= capped:
                    return results
        return results

    def runtime_capabilities(
        self,
        *,
        thread_id: str | None = None,
        permission_mode: PermissionMode | None = None,
        generation: PluginGeneration | None = None,
        allow_extensions: bool | None = None,
    ) -> list[Any]:
        capabilities: list[Any] = []
        effective_mode: PermissionMode = permission_mode or self._permission_mode
        if self._enable_permissions:
            if permission_mode is not None and permission_mode != self._permission_mode:
                capabilities.append(Permissions(mode=permission_mode))
            elif self._permissions_cap is not None:
                capabilities.append(self._permissions_cap)
        # Both clients present one interactive card per thread at a time.
        prompt_lock = asyncio.Lock()
        if self._enable_ask_user:
            async def answer(request: AskUserRequest) -> AskUserResponse:
                async with prompt_lock:
                    return await self._answer_ask_user(request, thread_id=thread_id)

            capabilities.append(AskUser(answerer=answer))

        async def resolve_nested(
            ctx: RunContext[Any], requests: DeferredToolRequests
        ) -> DeferredToolResults | None:
            # A nested manager carries the enclosing tool's context. Top-level
            # calls keep their standard AG-UI run-finished interrupt and resume.
            if ctx.tool_call_id is None or not requests.approvals:
                return None
            if not self._enable_ask_user:
                results = DeferredToolResults()
                for call in requests.approvals:
                    reason = f"Denied {call.tool_name}: approval requires an interactive session."
                    results.approvals[call.tool_call_id] = ToolDenied(reason)
                    self.publish_event(
                        CustomEvent(name=NOTICE_EVENT_NAME, value={"text": reason, "code": "approval_unavailable"}),
                        thread_id=thread_id,
                    )
                return results
            results = None
            if self._enable_permissions:
                async with prompt_lock:
                    results = await ask_permissions(
                        requests, partial(self._approve_nested_call, thread_id=thread_id)
                    )

            results = results or DeferredToolResults()
            for call in requests.approvals:
                if call.tool_call_id not in results.approvals:
                    results.approvals[call.tool_call_id] = ToolDenied(
                        f"Denied {call.tool_name}: nested approval is outside Ara Permissions."
                    )
            return results

        capabilities.append(HandleDeferredToolCalls(handler=resolve_nested))
        if self._enable_a2ui:
            capabilities.append(self._build_canvas_capability(thread_id or self._thread_id))
        if thread_id is not None:
            capabilities.append(self._build_steering_hook(thread_id))
        if self.project_mode == "chat":
            from ara.core.context_store import WorkspaceContextCapability

            capabilities.append(WorkspaceContextCapability(self._state_for(thread_id or self._thread_id)))
        if (self._allow_extensions if allow_extensions is None else allow_extensions) and effective_mode != "read-only":
            active_gen = generation or self.plugins.current
            capabilities.extend(active_gen.capabilities())
            if self._enable_ask_user and self._extension_help_cap is not None:
                capabilities.append(self._extension_help_cap)
        return capabilities

    async def stream_run(
        self,
        prompt: UserMessageContent | None = None,
        *,
        resume: list[InterruptDecision] | None = None,
        run_input: RunAgentInput | None = None,
        forwarded_props: dict[str, Any] | None = None,
    ) -> AsyncIterator[BaseEvent]:
        """Run one turn through `AraAGUIAdapter` and yield AG-UI 1.0 `BaseEvent`s.

        Runs on distinct `thread_id`s execute concurrently; runs targeting the
        same `thread_id` are serialized via a per-thread lock.

        For HTTP / AG-UI callers (`run_input is not None`), Ara manages canonical
        Pydantic AI `ModelMessage` history on the server (`manage_message_history='server'`)
        unless `forwardedProps.ara.stateless` is True (or a brand-new thread receives
        a multi-turn stateless transcript). This preserves provider-native items
        (encrypted reasoning, tool call item IDs, capability-framed memory snapshots)
        across turns so prompt caching stays intact.
        """
        run_id = run_input.run_id if run_input is not None else str(uuid4())
        thread_id = run_input.thread_id if run_input is not None else self._thread_id
        thread_lock = self._lock_for_thread(thread_id)
        self._thread_lock_users[thread_id] = self._thread_lock_users.get(thread_id, 0) + 1
        measure = self._perf.enabled
        waiting_since = time.monotonic() if measure else 0.0
        try:
            async with thread_lock:
                lock_wait_ms = (time.monotonic() - waiting_since) * 1000 if measure else 0.0
                token = CancellationToken()
                queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()

                producer_task = asyncio.create_task(
                    self._produce_turn(
                        thread_id=thread_id, run_id=run_id, prompt=prompt, resume=resume,
                        run_input=run_input, forwarded_props=forwarded_props,
                        token=token, queue=queue, lock_wait_ms=lock_wait_ms,
                    ),
                    name=f"ara-core-run-{run_id[:8]}",
                )
                self._producer_tasks.add(producer_task)

                def producer_done(task: asyncio.Task[None]) -> None:
                    self._producer_tasks.discard(task)
                    queue.put_nowait(None)

                producer_task.add_done_callback(producer_done)
                try:
                    while (item := await queue.get()) is not None:
                        yield item
                finally:
                    if not producer_task.done():
                        token.cancel()
                        producer_task.cancel()
                    try:
                        await producer_task
                    except asyncio.CancelledError:
                        if self._thread_status.get(thread_id) == "running":
                            self._set_thread_status(thread_id, "idle", run_id=run_id)
        finally:
            users = self._thread_lock_users[thread_id] - 1
            if users:
                self._thread_lock_users[thread_id] = users
            else:
                del self._thread_lock_users[thread_id]
                self._thread_locks.pop(thread_id, None)

    async def _produce_turn(
        self, *, thread_id: str, run_id: str, prompt: UserMessageContent | None,
        resume: list[InterruptDecision] | None, run_input: RunAgentInput | None,
        forwarded_props: dict[str, Any] | None = None,
        token: CancellationToken, queue: asyncio.Queue[BaseEvent | None], lock_wait_ms: float,
    ) -> None:
        with ExitStack() as contexts:
            thread_ctx_token = set_thread_id_context(thread_id)
            contexts.callback(reset_thread_id_context, thread_ctx_token)
            started_at = time.monotonic()
            agent_name = self._default_profile.name
            run_model_label = self._model_label
            span = contexts.enter_context(start_active_span(
                "ara.core.turn",
                tracer_name="ara.core.session",
                kind="internal",
                openinference_kind="CHAIN",
                attributes={
                    "ara.thread_id": thread_id,
                    "ara.run_id": run_id,
                    "ara.agent": agent_name,
                    "ara.model": run_model_label,
                    "session.id": thread_id,
                    "gen_ai.conversation.id": thread_id,
                },
            ))
            timing = self._perf.start_turn(
                thread_id, run_id, agent_name, run_model_label, lock_wait_ms=lock_wait_ms,
            ) if self._perf.enabled else None
            error = cancelled = interrupted = False
            interrupts = []
            output_chunks: list[str] | None = [] if _is_content_enabled() else None
            text_roles: dict[str, str] | None = {} if timing is not None or output_chunks is not None else None
            text_role = "assistant"
            if timing is not None:
                contexts.enter_context(timing.activate())

            active_gen: PluginGeneration | None = None
            saved_during_run = False
            # The outcome the turn's own save already recorded, so the common path writes once.
            stamped_outcome: RunOutcome | None = None
            pending_turn_messages: list[ModelMessage] | None = None
            step_run_id = None
            run_lock_fd: int | None = None
            history_arg = None
            try:
                if self._draining:
                    raise RuntimeError("Worker is draining.")
                await self._reconcile_thread_locked(thread_id)
                props = run_input.forwarded_props if run_input is not None else forwarded_props
                ara_props = props.get("ara", {}) if isinstance(props, dict) else {}
                ara_props = ara_props if isinstance(ara_props, dict) else {}
                requested_agent = ara_props.get("agent")
                profile = self._resolve_thread_profile(thread_id, requested_agent=requested_agent)
                agent_name = profile.name
                if span is not None:
                    span.set_attribute("ara.agent", agent_name)
                if timing is not None:
                    timing.agent = agent_name
                if self.is_chats_worker and self.owned_session(thread_id) is None:
                    self.create_session(thread_id, agent=agent_name)
                    profile = self._resolve_thread_profile(thread_id, requested_agent=agent_name)
                    agent_name = profile.name
                await self.start()
                active_gen = self.plugins.current
                active_gen.acquire()
                contexts.enter_context(bind_active_hosts(active_gen.hosts_map()))
                contexts.enter_context(active_surface_store(self._surface_store(thread_id)))

                self._active_tokens[thread_id] = token
                self._active_queues[thread_id] = queue
                self._thread_active_runs[thread_id] = run_id
                self._thread_run_started_at[thread_id] = datetime.now(UTC)
                if client_perf_enabled():
                    self._client_perf_runs[run_id] = (thread_id, current_trace_id())
                    self._client_perf_runs.move_to_end(run_id)
                    if len(self._client_perf_runs) > 256:
                        self._client_perf_runs.popitem(last=False)
                self._thread_live_events[thread_id] = []
                self._set_thread_status(thread_id, "running", run_id=run_id)
                self._record_run_lifecycle(thread_id, None)
                resume_entries = (
                    run_input.resume if run_input is not None
                    else build_resume_entries(resume) if resume else None
                )
                pending = self._thread_interrupt_ended_at.pop(thread_id, None)
                if timing is not None and pending is not None:
                    ids, ended_at = pending
                    if any(entry.interrupt_id in ids for entry in resume_entries or ()):
                        timing.deferred_approval_wait_ms = max(0.0, started_at - ended_at) * 1000
                self._thread_pending_interrupts.pop(thread_id, None)

                raw_model_override = ara_props.get("model")
                run_model, run_model_label = self._resolve_run_model(
                    str(raw_model_override).strip()
                    if isinstance(raw_model_override, str) and raw_model_override.strip()
                    else None
                )
                if not raw_model_override and run_model is None and profile.default_model_label:
                    run_model_label = profile.default_model_label
                has_effort_override = "reasoningEffort" in ara_props
                if has_effort_override:
                    run_effort = normalize_reasoning_effort(ara_props.get("reasoningEffort"))
                else:
                    run_effort = (self._reasoning_effort if profile is self._default_profile
                                  else profile.default_reasoning_effort)
                raw_perm = ara_props.get("permissionMode")
                run_permission_mode: PermissionMode = (
                    cast(PermissionMode, raw_perm)
                    if raw_perm in ("auto", "full", "read-only")
                    else self._permission_mode
                )
                explicit_stateless = bool(ara_props.get("stateless"))

                if timing is not None:
                    timing.model = run_model_label
                if span is not None:
                    span.set_attributes({
                        "ara.model": run_model_label,
                        "ara.permission_mode": run_permission_mode,
                    })

                if run_input is None:
                    resolved_prompt = (
                        materialize_non_native_parts(prompt, thread_id=thread_id)
                        if prompt is not None
                        else None
                    )
                    input_messages = (
                        [UserMessage(id=f"user-{uuid4().hex[:10]}", role="user", content=resolved_prompt)]
                        if resolved_prompt is not None
                        else []
                    )
                    effective_input = RunAgentInput(
                        thread_id=thread_id,
                        run_id=run_id,
                        protocol_version="1.0",
                        state={},
                        messages=input_messages,
                        tools=[],
                        context=[],
                        forwarded_props=dict(forwarded_props or {}),
                        resume=resume_entries,
                    )
                    history_arg: Sequence[ModelMessage] | None = self.message_history
                    manage_history: Literal["client", "server"] = "client"
                else:
                    # Materialize non-model-native binary attachments on the latest user turn
                    # (e.g. direct `POST /ag-ui` callers sending `.xlsx` / `.zip`).
                    effective_input = run_input
                    if effective_input.messages:
                        msgs_copy = list(effective_input.messages)
                        for idx in range(len(msgs_copy) - 1, -1, -1):
                            msg = msgs_copy[idx]
                            if isinstance(msg, UserMessage):
                                if isinstance(msg.content, list):
                                    resolved = materialize_non_native_parts(
                                        msg.content, thread_id=thread_id
                                    )
                                    if resolved != msg.content:
                                        msgs_copy[idx] = msg.model_copy(update={"content": resolved})
                                        effective_input = effective_input.model_copy(
                                            update={"messages": msgs_copy}
                                        )
                                break
                    if explicit_stateless:
                        history_arg = None
                        manage_history = "client"
                    else:
                        canonical = self._get_canonical_history(
                            thread_id,
                            include_pending_calls=bool(effective_input.resume),
                        )
                        if canonical:
                            history_arg = canonical
                            manage_history = "server"
                        elif len(effective_input.messages) <= 1:
                            history_arg = []
                            manage_history = "server"
                        else:
                            # Brand-new thread carrying a pre-built multi-turn transcript
                            # from a stateless external AG-UI caller.
                            history_arg = None
                            manage_history = "client"

                # Support standard AG-UI `forwardedProps.a2uiAction` for model-authored A2UI v1.0 actions
                # identically for both empty and populated `messages` (and both in-process and HTTP callers).
                if (
                    isinstance(effective_input.forwarded_props, dict)
                    and isinstance(effective_input.forwarded_props.get("a2uiAction"), dict)
                ):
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
                    effective_input = effective_input.model_copy(
                        update={"messages": [*effective_input.messages, action_user_msg]}
                    )

                if timing is not None and history_arg is not None:
                    timing.set_session_messages_count(len(history_arg))
                adapter = AraAGUIAdapter(
                    agent=profile.agent,
                    run_input=effective_input,
                    include_usage=True,
                    ag_ui_version="1.0",
                    manage_message_history=manage_history,
                )
                capabilities = self.runtime_capabilities(
                    thread_id=thread_id,
                    permission_mode=run_permission_mode,
                    generation=active_gen,
                    allow_extensions=profile.allow_extensions and self._allow_extensions,
                )
                run_workspace_dir = self.workspace_for(thread_id)
                if self.project_mode == "chat":
                    from ara.core.context_store import sync_uploads_mirror

                    await asyncio.to_thread(
                        sync_uploads_mirror, self._state_for(thread_id).canonical_uploads_dir,
                        run_workspace_dir / "uploads",
                    )
                if self._step_durability and self._session_store is not None:
                    from pydantic_ai_harness.step_persistence import StepPersistence

                    run_lock_fd = await asyncio.to_thread(self._try_acquire_session_run_lock, thread_id)
                    step_run_id = f"step-{uuid4().hex}"
                    capabilities.append(StepPersistence(
                        store=self._new_step_store(thread_id), run_id=step_run_id, capture_frontier=True,
                    ))
                workspace = LocalWorkspaceBackend(run_workspace_dir) if self._enable_workspace else None

                async def _on_complete(result: Any) -> None:
                    # A run that stops to ask for approval has not ended: no outcome to stamp.
                    paused = isinstance(getattr(result, "output", None), DeferredToolRequests)
                    await _save_history(list(result.all_messages()), None if paused else "completed")

                async def _on_cancel(cancelled: RunCancelled) -> None:
                    await _save_history(
                        cancelled_run_history(
                            cancelled, prompt_id=input_msg_id if not effective_input.resume else None,
                        ),
                        "cancelled",
                    )

                async def _save_history(msgs: list[ModelMessage], run_outcome: RunOutcome | None) -> None:
                    nonlocal saved_during_run, stamped_outcome
                    if timing is not None:
                        timing.set_session_messages_count(len(msgs))
                    self._thread_histories[thread_id] = msgs
                    if run_input is None and self._thread_id == thread_id:
                        self.message_history = msgs
                    if thread_id in self._thread_surfaces:
                        turns = list_user_turns(msgs)
                        turn_idx = max(0, len(turns) - 1) if turns else 0
                        async with self._surface_lock(thread_id):
                            cur_s = self._thread_surfaces.get(thread_id)
                            if cur_s is not None and (cur_s.surfaces or cur_s.canvas_rev > 0):
                                cp_state = cur_s.record_turn_checkpoint(turn_idx)
                                await self._commit_surface_state(thread_id, cp_state)
                    if self._session_store is not None:
                        await asyncio.to_thread(
                            self.save_session,
                            messages=msgs,
                            thread_id=thread_id,
                            model=run_model_label,
                            reasoning_effort=run_effort,
                            use_default_effort=not has_effort_override,
                            run_outcome=run_outcome,
                            agent_name=agent_name,
                            clear_active_step=True,
                        )
                        stamped_outcome = run_outcome
                    saved_during_run = True

                input_content: UserMessageContent | None = prompt
                input_msg_id: str | None = None
                if effective_input.messages:
                    for msg in reversed(effective_input.messages):
                        if getattr(msg, "role", None) == "user":
                            msg_content = getattr(msg, "content", None)
                            if content_has_payload(msg_content):
                                input_content = msg_content
                                input_msg_id = str(getattr(msg, "id", "") or "") or None
                                break
                input_prompt_text = extract_text_from_content(
                    input_content, include_attachment_fallback=True
                )
                if content_has_payload(input_content) and not effective_input.resume:
                    wire_content: Any = (
                        [
                            p.model_dump(mode="json", by_alias=True, exclude_none=True)
                            for p in input_content
                        ]
                        if isinstance(input_content, list)
                        else input_content
                    )
                    self._record_journal_event(
                        thread_id,
                        CustomEvent(
                            name=USER_SUBMITTED_EVENT_NAME,
                            value={
                                "threadId": thread_id,
                                "runId": run_id,
                                "messageId": input_msg_id,
                                "content": wire_content,
                            },
                        ),
                        run_id=run_id,
                    )
                    # Keep in-memory thread history pinned to committed pre-turn messages during the
                    # active run (so mid-run snapshots never duplicate `ara.user.submitted`), while
                    # writing the submitted prompt to disk so mid-turn errors or restarts never lose it.
                    committed_before_turn = list(history_arg or ())
                    self._thread_histories.setdefault(thread_id, list(committed_before_turn))
                    from pydantic_ai.messages import ModelRequest, UserPromptPart

                    accepted_content = (
                        agui_content_to_user_content(input_content)
                        if isinstance(input_content, list) else input_content
                    )
                    if accepted_content:
                        pending_turn_messages = [
                            *committed_before_turn,
                            ModelRequest(parts=[UserPromptPart(content=accepted_content)]),
                        ]
                if self._session_store is not None and (step_run_id or pending_turn_messages is not None):
                    started_summary = await asyncio.to_thread(
                        self._ensure_session_persisted_for_prompt, thread_id, input_prompt_text,
                        model=run_model_label, reasoning_effort=run_effort, use_default_effort=False,
                        existing_messages=list(history_arg or ()), pending_messages=pending_turn_messages,
                        agent_name=agent_name,
                        active_step=(step_run_id, self._runtime_id, datetime.now(UTC)) if step_run_id else None,
                    )
                    if started_summary is not None:
                        self._broadcast_session_updated(started_summary)

                record_span_input(span, input_prompt_text)
                log_event(
                    logger, logging.INFO, "Core turn started", event="turn.start",
                    agent=agent_name, model=run_model_label,
                    permission_mode=run_permission_mode,
                )
                async for agui_event in adapter.run_stream(
                    output_type=[str, DeferredToolRequests],
                    message_history=history_arg,
                    conversation_id=thread_id,
                    model=run_model,
                    model_settings=self._build_run_model_settings(
                        run_effort, use_default=False
                    ),
                    cancellation_token=token,
                    capabilities=capabilities or None,
                    workspace=workspace,
                    on_complete=_on_complete,
                    on_cancel=_on_cancel,
                ):
                    if timing is not None and timing.first_event_ms is None and not isinstance(
                        agui_event, _TURN_NON_PROGRESS_EVENTS
                    ):
                        elapsed = timing.mark_first_event()
                        if span is not None:
                            span.add_event("first_event", {"ara.elapsed_ms": elapsed})
                    if text_roles is not None:
                        if isinstance(agui_event, TextMessageStartEvent):
                            text_role = agui_event.role or "assistant"
                            text_roles[agui_event.message_id] = text_role
                        elif isinstance(agui_event, TextMessageChunkEvent):
                            if agui_event.message_id is not None:
                                text_role = agui_event.role or text_roles.get(agui_event.message_id, "assistant")
                                text_roles[agui_event.message_id] = text_role
                            elif agui_event.role is not None:
                                text_role = agui_event.role
                        if isinstance(agui_event, (TextMessageContentEvent, TextMessageChunkEvent)):
                            role = (
                                text_roles.get(agui_event.message_id, "assistant")
                                if isinstance(agui_event, TextMessageContentEvent)
                                else text_role
                            )
                            if (
                                agui_event.delta
                                and role == "assistant"
                                and getattr(agui_event, "subagent_run_id", None) is None
                            ):
                                if timing is not None and timing.ttft_ms is None:
                                    elapsed = timing.mark_first_token()
                                    if span is not None:
                                        span.add_event("first_token", {"ara.elapsed_ms": elapsed})
                                if output_chunks is not None:
                                    output_chunks.append(agui_event.delta)
                    if timing is not None and isinstance(agui_event, (ToolCallStartEvent, ToolCallChunkEvent)):
                        if agui_event.subagent_run_id is None:
                            timing.record_tool_call(agui_event.tool_call_id)
                    if isinstance(agui_event, RunErrorEvent):
                        error = True
                        err_type, err_code, http_status = _classify_run_error(
                            agui_event.message, code=agui_event.code,
                        )
                        record_span_error(
                            span, agui_event.message, error_type=err_type or "RunError",
                        )
                        if _is_content_enabled():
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
                            err_msg = (
                                f"Core turn error ({', '.join(meta_parts)})"
                                if meta_parts
                                else "Core turn error"
                            )
                        log_event(
                            logger,
                            logging.ERROR,
                            err_msg,
                            event="turn.error",
                            model=run_model_label,
                            error_type=err_type or "RunError",
                            error_code=err_code,
                            http_status=http_status,
                            outcome="error",
                        )
                    elif isinstance(agui_event, RunFinishedEvent):
                        if isinstance(agui_event.outcome, RunFinishedCancelledOutcome):
                            cancelled = True
                        elif isinstance(agui_event.outcome, RunFinishedInterruptOutcome):
                            interrupted = True
                            interrupts = agui_event.outcome.interrupts
                    if not isinstance(agui_event, JournaledCustomEvent):
                        self._record_journal_event(thread_id, agui_event, run_id=run_id)
                    queue.put_nowait(agui_event)
                if output_chunks:
                    record_span_output(span, "".join(output_chunks))
                if self.status_chips():
                    chip_ev = self.status_snapshot_event()
                    self._record_journal_event(thread_id, chip_ev, run_id=run_id)
                    queue.put_nowait(chip_ev)
            except asyncio.CancelledError:
                cancelled = True
                cancel_ev = RunFinishedEvent(
                    thread_id=thread_id, run_id=run_id,
                    outcome=RunFinishedCancelledOutcome(),
                )
                self._record_journal_event(thread_id, cancel_ev, run_id=run_id)
                queue.put_nowait(cancel_ev)
            except Exception as exc:
                error = True
                err_type, err_code, http_status = _classify_run_error(str(exc), exc=exc)
                record_span_error(span, str(exc), error_type=err_type or type(exc).__name__)
                err_detail = f"Core turn raised {type(exc).__name__}"
                if http_status is not None and not _is_content_enabled():
                    err_detail += f" (HTTP {http_status})"
                if _is_content_enabled():
                    err_detail += f": {exc}"
                log_event(
                    logger,
                    logging.ERROR,
                    err_detail,
                    event="turn.exception",
                    model=run_model_label,
                    error_type=type(exc).__name__,
                    error_code=err_code,
                    http_status=http_status,
                    outcome="error",
                )
                err_ev = RunErrorEvent(message=str(exc))
                self._record_journal_event(thread_id, err_ev, run_id=run_id)
                queue.put_nowait(err_ev)
            finally:
                if active_gen is not None:
                    with anyio.CancelScope(shield=True):
                        active_gen.release()
                outcome: Outcome = (
                    "error" if error else "cancelled" if cancelled
                    else "interrupt" if interrupted else "ok"
                )
                if step_run_id is not None and not saved_during_run:
                    try:
                        with anyio.CancelScope(shield=True):
                            if cancelled:
                                self.save_session(
                                    messages=pending_turn_messages or list(history_arg or ()),
                                    thread_id=thread_id, model=run_model_label, agent_name=agent_name,
                                    run_outcome="cancelled", clear_active_step=True,
                                )
                            elif error:
                                await self._reconcile_thread_locked(thread_id, live_failure=True)
                    except Exception:
                        logger.exception("Could not finalize step history for %s", thread_id)
                self._release_session_run_lock(run_lock_fd)
                if not (step_run_id is not None and not saved_during_run) and outcome == "error" and not saved_during_run and pending_turn_messages is not None:
                    self._thread_histories[thread_id] = list(pending_turn_messages)
                    if run_input is None and self._thread_id == thread_id:
                        self.message_history = list(pending_turn_messages)
                final_status: ThreadStatus = "idle"
                if outcome == "error":
                    final_status = "error"
                elif outcome == "interrupt":
                    final_status = "needs_approval"
                    self._thread_pending_interrupts[thread_id] = [
                        item.model_dump(mode="json", by_alias=True)
                        if hasattr(item, "model_dump")
                        else dict(item)
                        for item in interrupts
                    ]
                    self._thread_interrupt_ended_at[thread_id] = (
                        {item.id for item in interrupts}, time.monotonic(),
                    )
                if self._active_tokens.get(thread_id) is token:
                    self._active_tokens.pop(thread_id, None)
                if self._active_queues.get(thread_id) is queue:
                    self._active_queues.pop(thread_id, None)
                if self._thread_active_runs.get(thread_id) == run_id:
                    self._thread_active_runs.pop(thread_id, None)
                    self._thread_run_started_at.pop(thread_id, None)
                    self._thread_live_events.pop(thread_id, None)
                    self._set_thread_status(thread_id, final_status, run_id=run_id)
                    run_outcome: RunOutcome = (
                        "completed" if outcome == "ok"
                        else "failed" if outcome == "error" else "cancelled"
                    )
                    # Paused for approval: the run has not ended. Otherwise stamp it here only
                    # when the turn's save did not (errors, or nothing was saved).
                    if outcome != "interrupt" and stamped_outcome != run_outcome:
                        self._record_run_lifecycle(thread_id, run_outcome)
                _finish_turn(
                    self._perf, timing, span, outcome,
                    started_at=started_at, run_id=run_id, model=run_model_label,
                )

    async def aclose(self) -> None:
        self._closed = True
        self.cancel()
        for task in list(self._detached_run_tasks.values()):
            if not task.done():
                task.cancel()
        if self._detached_run_tasks:
            await asyncio.gather(*self._detached_run_tasks.values(), return_exceptions=True)
            self._detached_run_tasks.clear()
            self._detached_run_responses.clear()
        current_task = asyncio.current_task()
        producers = self._producer_tasks - {current_task}
        for task in producers:
            if not task.done():
                task.cancel()
        if producers:
            await asyncio.gather(*producers, return_exceptions=True)
        # Cancel & drain in-flight start() / request_reload() tasks so none can commit or leak after close.
        inflight = [t for t in list(self._inflight_lifecycle_tasks) if t is not current_task]
        for task in inflight:
            if not task.done():
                task.cancel()
        if inflight:
            await asyncio.gather(*inflight, return_exceptions=True)
        self._inflight_lifecycle_tasks.clear()
        # Cancel background retire/event tasks before sweeping remaining lifespans.
        if self._bg_tasks:
            bg_tasks = [t for t in list(self._bg_tasks) if t is not current_task]
            for task in bg_tasks:
                if not task.done():
                    task.cancel()
            if bg_tasks:
                await asyncio.gather(*bg_tasks, return_exceptions=True)
            self._bg_tasks.clear()
        self._perf.close()
        self._client_perf_runs.clear()
        self._thread_pending_interrupts.clear()
        self._thread_interrupt_ended_at.clear()
        # Stop all current, retired, and any leftover in-flight extension lifespans cleanly.
        all_gens = [
            self.plugins.current,
            *list(self._retired_generations.values()),
            *list(self._inflight_generations.values()),
        ]
        seen_ext_ids: set[int] = set()
        to_stop: list[LoadedExtension] = []
        for gen in all_gens:
            for loaded in gen.extensions:
                if id(loaded) in seen_ext_ids:
                    continue
                seen_ext_ids.add(id(loaded))
                to_stop.append(loaded)
        if to_stop:
            try:
                await self._stop_extensions(to_stop)
            except asyncio.CancelledError:
                pass
        self._retired_generations.clear()
        self._inflight_generations.clear()
        self._thread_surfaces.clear()
        self._surface_locks.clear()
        await self._surface_handler_runner.aclose()
        # Cleanly close stateful subprocess-backed models (e.g. `claude:`, `google-ai:`)
        # before event-loop shutdown so async generators never tear down cross-task.
        candidates: list[Any] = [
            self._model_override,
            getattr(self._agent, "model", None),
            *self._model_cache.values(),
            *(profile.agent.model for profile in self._profile_cache.values()),
        ]
        seen_ids: set[int] = set()
        for candidate in candidates:
            if candidate is None or id(candidate) in seen_ids:
                continue
            seen_ids.add(id(candidate))
            aexit = getattr(candidate, "__aexit__", None)
            if callable(aexit):
                try:
                    await aexit(None, None, None)
                except Exception:
                    pass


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
        fields["duration_ms"] = int((time.monotonic() - started_at) * 1000)
    if outcome == "cancelled":
        log_event(logger, logging.INFO, "Core turn cancelled", event="turn.cancelled", model=model, outcome=outcome)
    duration_ms = fields["duration_ms"]
    elapsed = f"{duration_ms / 1000:.1f}s" if duration_ms >= 1000 else f"{int(duration_ms)}ms"
    log_event(
        logger, logging.INFO, f"Core turn finished ({outcome}, {model}, {elapsed})",
        event="turn.finish", model=model, outcome=outcome, **fields,
    )


def _resolve_context_window(model: Model | None, model_ref: str) -> int | None:
    if model is not None:
        ctx = getattr(model.profile, "context_window", None)
        if isinstance(ctx, int) and ctx > 0:
            return ctx
    parsed = parse_provider_model(model_ref)
    if parsed is not None:
        provider, _, name = parsed
        canonical = PROVIDER_SETTINGS_FAMILY.get(provider, provider)
        if provider == "x":
            canonical = "xai"
        found = lookup_context_window(canonical, name)
        if found:
            return found
    try:
        profile = infer_model_profile(model_ref)
        ctx = getattr(profile, "context_window", None)
        if isinstance(ctx, int) and ctx > 0:
            return ctx
    except Exception:
        pass
    return None
