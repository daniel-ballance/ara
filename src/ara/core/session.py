"""Core Ara session runtime (`AraRuntime`) producing AG-UI 1.0 streams.

`AraRuntime` is the heart of `ara-core`: it owns the Pydantic AI `Agent`,
workspace backend, `Permissions`, `AskUser`, `A2UICapability`, hot-reloadable
`PluginRegistry`, conversation history, and `AraAGUIAdapter`.

Interfaces (`ara-tui`, `ara serve` HTTP SSE, or future web UIs) simply consume
the `ag_ui.core.BaseEvent` stream `AraRuntime` yields.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import time
from collections.abc import AsyncIterator, Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from ag_ui.core import (
    ActivityDeltaEvent,
    ActivitySnapshotEvent,
    BaseEvent,
    CustomEvent,
    MessagesSnapshotEvent,
    ResumeEntry,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    TextMessageChunkEvent,
    TextMessageContentEvent,
    UserMessage,
)
from pydantic import BaseModel, Field
from pydantic_ai import Agent, CancellationToken, DeferredToolRequests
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
from pydantic_ai_harness.permissions import PermissionMode, Permissions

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
from ara.core.a2ui import (
    STATUS_ACTIVITY_TYPE,
    STATUS_MESSAGE_ID,
    A2UICapability,
    StatusChip,
)
from ara.core.plugins import CommandSpec, PluginRegistry, PluginSummary, ReloadResult
from ara.core.sessions import SessionStore, SessionSummary, messages_to_agui_snapshot
from ara.telemetry import (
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
    return bool(telemetry_status().get("include_content"))
lazy from ara.core.mcp_plugin import (
    AraMCPPlugin,
    MCPServerConfig,
    has_untrusted_project_mcp,
    load_mcp_server_configs,
)

logger = logging.getLogger("ara.core.session")

ASK_USER_EVENT_NAME = "ara.ask_user"
NOTICE_EVENT_NAME = "ara.notice"
WAKEUP_EVENT_NAME = "ara.wakeup"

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


class _RuntimePluginContext:
    """`PluginContext` implementation emitting pure AG-UI events into a command stream."""

    def __init__(self, runtime: AraRuntime, emitted: list[BaseEvent]) -> None:
        self._runtime = runtime
        self._emitted = emitted
        self.queued_prompts: list[str] = []

    @property
    def workspace_dir(self) -> Path:
        return self._runtime.workspace_dir

    async def emit_surface(
        self,
        surface_id: str,
        *,
        title: str | None = None,
        components: list[dict[str, Any]] | None = None,
        data: dict[str, Any] | None = None,
        replace: bool = True,
    ) -> None:
        content: dict[str, Any] = {}
        if title is not None:
            content["title"] = title
        if components is not None:
            content["components"] = components
        if data is not None:
            content["data"] = data
        self._emitted.append(
            ActivitySnapshotEvent(
                message_id=surface_id,
                activity_type="a2ui",
                content=content,
                replace=replace,
            )
        )

    async def patch_surface(self, surface_id: str, patch: list[dict[str, Any]]) -> None:
        self._emitted.append(
            ActivityDeltaEvent(
                message_id=surface_id,
                activity_type="a2ui",
                patch=patch,  # type: ignore[arg-type]
            )
        )

    async def publish_status(self) -> None:
        self._emitted.append(self._runtime.status_snapshot_event())

    async def notify(self, text: str, *, level: str = "info") -> None:
        self._emitted.append(
            CustomEvent(
                name=NOTICE_EVENT_NAME,
                value={"text": text, "level": level},
            )
        )

    async def send_prompt(self, prompt: str) -> None:
        self.queued_prompts.append(prompt)


def _is_hard_read_only_agent(agent: Agent[Any, Any]) -> bool:
    """Return True when `agent` is a read-only spec (FileSystem(read_only=True) and no Shell)."""
    root_cap = getattr(agent, "_root_capability", None)
    caps = getattr(root_cap, "capabilities", None) or ()
    has_ro_fs = False
    for cap in caps:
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
        session_store: SessionStore | None = None,
        enable_persistence: bool = False,
        enable_workspace: bool = True,
        enable_permissions: bool = True,
        enable_ask_user: bool = True,
        enable_a2ui: bool = True,
        thread_id: str | None = None,
    ) -> None:
        self._agent = agent
        self.workspace_dir = (workspace_dir or Path.cwd()).resolve()
        self._permission_mode: PermissionMode = permission_mode
        self._enable_workspace = enable_workspace
        self._enable_permissions = enable_permissions
        self._enable_ask_user = enable_ask_user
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
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._thread_locks: dict[str, asyncio.Lock] = {}
        self._is_read_only_agent = _is_hard_read_only_agent(agent)

        if plugins is not None:
            self.plugins = plugins
        elif self._is_read_only_agent and mcp_servers is None:
            # Hard read-only specs (e.g. `review.yaml`) must not inherit arbitrary
            # workspace/user plugins or mutating MCP servers by default.
            self.plugins = PluginRegistry(load_entry_points=False)
        else:
            if mcp_servers is not None:
                resolved_mcp = list(mcp_servers)
                untrusted = False
            else:
                resolved_mcp = load_mcp_server_configs(self.workspace_dir)
                untrusted = has_untrusted_project_mcp(self.workspace_dir)
            builtins = (
                [AraMCPPlugin(resolved_mcp, untrusted_project_file=untrusted)]
                if (resolved_mcp or untrusted)
                else []
            )
            self.plugins = PluginRegistry.for_workspace(
                self.workspace_dir, builtins=builtins
            )
        self.plugins.reload()
        self._attach_plugins()

        self._model_override: Model | None = None
        self._model_label: str = "default"
        self._context_window: int | None = None
        self._init_model(model)
        self._reasoning_effort: str | None = self._detect_default_reasoning_effort()

        self._active_tokens: dict[str, CancellationToken] = {}
        self._active_queues: dict[str, asyncio.Queue[BaseEvent | None]] = {}
        self._pending_ask_futures: dict[str, tuple[str | None, asyncio.Future[AskUserResponse]]] = {}
        self._permissions_cap = Permissions(mode=permission_mode) if enable_permissions else None
        self._a2ui_cap = A2UICapability() if enable_a2ui else None

    def _spawn_bg_task(self, coro: Any) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _attach_plugins(self) -> None:
        for plugin in self.plugins.plugins:
            on_attach = getattr(plugin, "on_attach", None)
            if callable(on_attach):
                on_attach(self)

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

    def trigger_wakeup(self, prompt: str, *, thread_id: str | None = None) -> None:
        """Deliver a background wakeup prompt scoped to `thread_id` (or active thread)."""
        from ara.telemetry import _THREAD_ID_VAR

        target_thread = thread_id or _THREAD_ID_VAR.get() or self._thread_id
        for cb in list(self._wakeup_listeners):
            try:
                params = inspect.signature(cb).parameters
                accepts_two = len(params) >= 2 or any(
                    p.kind == inspect.Parameter.VAR_POSITIONAL for p in params.values()
                )
                res = cb(prompt, target_thread) if accepts_two else cb(prompt)
                if inspect.isawaitable(res):
                    self._spawn_bg_task(res)
            except Exception:
                pass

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
        self._reasoning_effort = normalize_reasoning_effort(effort)
        return self._reasoning_effort

    def _build_run_model_settings(self) -> ModelSettings | None:
        if self._reasoning_effort is None:
            return None
        thinking: ThinkingLevel = (
            False
            if self._reasoning_effort == "none"
            else cast(ThinkingLevel, self._reasoning_effort)
        )
        return ModelSettings(thinking=thinking)

    @property
    def permission_mode(self) -> PermissionMode:
        return self._permission_mode

    def set_permission_mode(self, mode: PermissionMode) -> None:
        self._permission_mode = mode
        if self._enable_permissions:
            self._permissions_cap = Permissions(mode=mode)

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

    def reload_plugins(self) -> ReloadResult:
        """Hot-reload `.ara/plugins/*.py` and `.ara/prompts/*.md` in place."""
        result = self.plugins.reload()
        self._attach_plugins()
        return result

    @property
    def session_store(self) -> SessionStore | None:
        return self._session_store

    def save_session(self, *, messages: Sequence[ModelMessage] | None = None, thread_id: str | None = None) -> SessionSummary | None:
        """Persist current conversation history when persistence is enabled."""
        if self._session_store is None:
            return None
        hist = list(self.message_history if messages is None else messages)
        if not hist:
            return None
        summary = self._session_store.save(
            session_id=thread_id or self._thread_id,
            workspace_dir=self.workspace_dir,
            agent_name=self._agent.name or "ara",
            model=self._model_label,
            reasoning_effort=self._reasoning_effort,
            messages=hist,
        )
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
        limit: int = 50,
    ) -> list[SessionSummary]:
        """List persisted sessions newest-first."""
        store = self._session_store or SessionStore()
        return store.list(
            workspace_dir=None if all_workspaces else self.workspace_dir,
            query=query,
            limit=limit,
        )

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
        deleted = store.delete(cleaned, exact=exact)
        if deleted and cleaned == self._thread_id:
            self.reset()
        return deleted

    def fork_session(
        self,
        *,
        source_session_id: str | None = None,
        title: str | None = None,
        mutate_runtime: bool = True,
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        """Branch the active (or specified persisted) conversation into a brand-new session ID."""
        if mutate_runtime and self._is_thread_running(self._thread_id):
            raise RuntimeError("Cannot fork while a turn is active.")

        store = self._session_store or SessionStore()
        existing_title = ""
        if source_session_id is not None:
            # Explicit source IDs MUST load strictly; never fall back to shared runtime history.
            meta, messages = store.load(source_session_id)
            existing_title = meta.title
        else:
            messages = list(self.message_history)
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

        new_id = str(uuid4())
        fork_title = title.strip() if title and title.strip() else None
        if fork_title is None and existing_title:
            fork_title = (
                existing_title
                if existing_title.endswith("(fork)")
                else f"{existing_title} (fork)"
            )
        summary = store.save(
            session_id=new_id,
            workspace_dir=self.workspace_dir,
            agent_name=self._agent.name or "ara",
            model=self._model_label,
            reasoning_effort=self._reasoning_effort,
            messages=messages,
            title=fork_title,
        )
        if mutate_runtime:
            self._thread_id = summary.session_id
            self.message_history = messages
        return summary, messages_to_agui_snapshot(messages)

    def snapshot_event(self) -> MessagesSnapshotEvent:
        """Build an AG-UI 1.0 `MessagesSnapshotEvent` for the current history."""
        return messages_to_agui_snapshot(self.message_history)

    def resume_session(
        self, session_id: str, *, restore_model: bool = True
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        """Load a persisted session by ID (or prefix) into this runtime."""
        store = self._session_store or SessionStore()
        summary, messages = store.load(session_id)
        self._thread_id = summary.session_id
        self.message_history = messages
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
        return summary, messages_to_agui_snapshot(messages)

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

    def list_commands(self) -> list[CommandSpec]:
        return self.plugins.command_specs()

    def describe_plugins(self) -> list[PluginSummary]:
        return self.plugins.summaries()

    def reset(self) -> None:
        self.message_history.clear()
        self._thread_id = str(uuid4())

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
        if not self._enable_ask_user:
            return AskUserResponse(cancelled=True)
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[AskUserResponse] = loop.create_future()
        self._pending_ask_futures[request.id] = (thread_id, fut)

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
        self.publish_event(
            CustomEvent(
                name=ASK_USER_EVENT_NAME,
                value=prompt.model_dump(mode="json"),
            ),
            thread_id=thread_id,
        )
        try:
            return await asyncio.wait_for(fut, timeout=300.0)
        except TimeoutError:
            return AskUserResponse(cancelled=True)
        finally:
            self._pending_ask_futures.pop(request.id, None)

    async def execute_command(self, raw: str) -> AsyncIterator[BaseEvent]:
        """Execute a core plugin command or prompt template, yielding pure AG-UI events."""
        parts = raw.strip().split(maxsplit=1)
        cmd_name = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        cmds = self.plugins.commands()
        if cmd_name not in cmds:
            raise KeyError(cmd_name)

        emitted: list[BaseEvent] = []
        ctx = _RuntimePluginContext(self, emitted)
        outcome = cmds[cmd_name].handler(ctx, arg)
        if inspect.isawaitable(outcome):
            await outcome

        for ev in emitted:
            yield ev
        # Always sync latest status chips after a command completes.
        yield self.status_snapshot_event()

        for prompt_text in ctx.queued_prompts:
            async for ev in self.stream_run(prompt_text):
                yield ev

    def list_workspace_files(self, *, query: str | None = None, limit: int = 200) -> list[str]:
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
        root = self.workspace_dir
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames if d not in ignored and not d.startswith(".")
            )
            for fname in sorted(filenames):
                if fname.startswith("."):
                    continue
                rel = Path(dirpath, fname).relative_to(root).as_posix()
                if needle and needle not in rel.lower():
                    continue
                results.append(rel)
                if len(results) >= capped:
                    return results
        return results

    def runtime_capabilities(self, *, thread_id: str | None = None) -> list[Any]:
        capabilities: list[Any] = []
        if self._permissions_cap is not None:
            capabilities.append(self._permissions_cap)
        if self._enable_ask_user:
            capabilities.append(
                AskUser(answerer=partial(self._answer_ask_user, thread_id=thread_id))
            )
        if self._a2ui_cap is not None:
            capabilities.append(self._a2ui_cap)
        capabilities.extend(self.plugins.capabilities())
        return capabilities

    async def stream_run(
        self,
        prompt: str | None = None,
        *,
        resume: list[InterruptDecision] | None = None,
        run_input: RunAgentInput | None = None,
    ) -> AsyncIterator[BaseEvent]:
        """Run one turn through `AraAGUIAdapter` and yield AG-UI 1.0 `BaseEvent`s.

        Runs on distinct `thread_id`s execute concurrently; runs targeting the
        same `thread_id` are serialized via a per-thread lock.
        """
        run_id = run_input.run_id if run_input is not None else str(uuid4())
        thread_id = run_input.thread_id if run_input is not None else self._thread_id
        thread_lock = self._lock_for_thread(thread_id)
        try:
          async with thread_lock:
            token = CancellationToken()
            queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()
            self._active_tokens[thread_id] = token
            self._active_queues[thread_id] = queue

            if run_input is None:
                input_messages = (
                    [UserMessage(id=f"user-{uuid4().hex[:10]}", role="user", content=prompt)]
                    if prompt is not None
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
                    forwarded_props={},
                    resume=build_resume_entries(resume) if resume else None,
                )
                history_arg: Sequence[ModelMessage] | None = self.message_history
            else:
                effective_input = run_input
                # Stateless HTTP callers supply full `run_input.messages` directly.
                history_arg = None

            adapter = AraAGUIAdapter(
                agent=self._agent,
                run_input=effective_input,
                include_usage=True,
                ag_ui_version="1.0",
            )
            capabilities = self.runtime_capabilities(thread_id=thread_id)
            workspace = LocalWorkspaceBackend(self.workspace_dir) if self._enable_workspace else None

            def _on_complete(result: Any) -> None:
                msgs = list(result.all_messages())
                if run_input is None and self._thread_id == thread_id:
                    self.message_history = msgs
                    self.save_session(messages=msgs, thread_id=thread_id)
                elif run_input is not None:
                    self.save_session(messages=msgs, thread_id=thread_id)

            def _on_cancel(cancelled: RunCancelled) -> None:
                msgs = list(cancelled.all_messages())
                if run_input is None and self._thread_id == thread_id:
                    self.message_history = msgs
                    self.save_session(messages=msgs, thread_id=thread_id)
                elif run_input is not None:
                    self.save_session(messages=msgs, thread_id=thread_id)

            async def _producer() -> None:
                thread_ctx_token = set_thread_id_context(thread_id)
                started_at = time.monotonic()
                output_chunks: list[str] = []
                input_prompt = prompt
                if input_prompt is None and effective_input.messages:
                    for msg in reversed(effective_input.messages):
                        if getattr(msg, "role", None) == "user":
                            content = getattr(msg, "content", None)
                            if isinstance(content, str) and content.strip():
                                input_prompt = content
                                break

                with start_active_span(
                    "ara.core.turn",
                    tracer_name="ara.core.session",
                    kind="internal",
                    openinference_kind="CHAIN",
                    attributes={
                        "ara.thread_id": thread_id,
                        "ara.run_id": run_id,
                        "ara.agent": self._agent.name or "ara",
                        "ara.model": self._model_label,
                        "ara.permission_mode": self._permission_mode,
                        "session.id": thread_id,
                        "gen_ai.conversation.id": thread_id,
                    },
                ) as span:
                    record_span_input(span, input_prompt)
                    log_event(
                        logger,
                        logging.INFO,
                        "Core turn started",
                        event="turn.start",
                        agent=self._agent.name or "ara",
                        model=self._model_label,
                        permission_mode=self._permission_mode,
                    )
                    outcome = "ok"
                    try:
                        async for agui_event in adapter.run_stream(
                            output_type=[str, DeferredToolRequests],
                            message_history=history_arg,
                            conversation_id=thread_id,
                            model=self._model_override,
                            model_settings=self._build_run_model_settings(),
                            cancellation_token=token,
                            capabilities=capabilities or None,
                            workspace=workspace,
                            on_complete=_on_complete,
                            on_cancel=_on_cancel,
                        ):
                            if isinstance(
                                agui_event, (TextMessageContentEvent, TextMessageChunkEvent)
                            ) and agui_event.delta:
                                output_chunks.append(agui_event.delta)
                            if isinstance(agui_event, RunErrorEvent):
                                outcome = "error"
                                record_span_error(span, agui_event.message, error_type="RunError")
                                log_event(
                                    logger,
                                    logging.ERROR,
                                    "Core turn error"
                                    if not _is_content_enabled()
                                    else f"Core turn error: {agui_event.message}",
                                    event="turn.error",
                                    model=self._model_label,
                                    outcome="error",
                                )
                            elif isinstance(agui_event, RunFinishedEvent) and isinstance(
                                agui_event.outcome, RunFinishedCancelledOutcome
                            ):
                                outcome = "cancelled"
                                record_span_cancelled(span)
                                log_event(
                                    logger,
                                    logging.INFO,
                                    "Core turn cancelled",
                                    event="turn.cancelled",
                                    model=self._model_label,
                                    outcome="cancelled",
                                )
                            await queue.put(agui_event)
                        if output_chunks:
                            record_span_output(span, "".join(output_chunks))
                        if outcome == "ok":
                            record_span_ok(span)
                        if self.status_chips():
                            await queue.put(self.status_snapshot_event())
                        duration_ms = int((time.monotonic() - started_at) * 1000)
                        elapsed_label = (
                            f"{duration_ms / 1000:.1f}s"
                            if duration_ms >= 1000
                            else f"{duration_ms}ms"
                        )
                        log_event(
                            logger,
                            logging.INFO,
                            f"Core turn finished ({outcome}, {self._model_label}, {elapsed_label})",
                            event="turn.finish",
                            model=self._model_label,
                            duration_ms=duration_ms,
                            outcome=outcome,
                        )
                    except asyncio.CancelledError:
                        record_span_cancelled(span)
                        duration_ms = int((time.monotonic() - started_at) * 1000)
                        log_event(
                            logger,
                            logging.INFO,
                            "Core turn cancelled",
                            event="turn.cancelled",
                            model=self._model_label,
                            duration_ms=duration_ms,
                            outcome="cancelled",
                        )
                        await queue.put(
                            RunFinishedEvent(
                                thread_id=thread_id,
                                run_id=run_id,
                                outcome=RunFinishedCancelledOutcome(),
                            )
                        )
                    except Exception as exc:
                        record_span_error(span, str(exc), error_type=type(exc).__name__)
                        duration_ms = int((time.monotonic() - started_at) * 1000)
                        err_detail = (
                            f"Core turn raised {type(exc).__name__}: {exc}"
                            if _is_content_enabled()
                            else f"Core turn raised {type(exc).__name__}"
                        )
                        log_event(
                            logger,
                            logging.ERROR,
                            err_detail,
                            event="turn.exception",
                            model=self._model_label,
                            duration_ms=duration_ms,
                            error_type=type(exc).__name__,
                            outcome="error",
                        )
                        await queue.put(RunErrorEvent(message=str(exc)))
                    finally:
                        reset_thread_id_context(thread_ctx_token)
                        # Detach active queue BEFORE sending sentinel so concurrent
                        # background `publish_event()` calls route to background listeners
                        # instead of landing behind the `None` sentinel.
                        if self._active_queues.get(thread_id) is queue:
                            self._active_queues.pop(thread_id, None)
                        await queue.put(None)

            producer_task = asyncio.create_task(_producer(), name=f"ara-core-run-{run_id[:8]}")
            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    yield item
            finally:
                if not producer_task.done():
                    token.cancel()
                    producer_task.cancel()
                try:
                    await producer_task
                except asyncio.CancelledError:
                    pass
                if self._active_tokens.get(thread_id) is token:
                    self._active_tokens.pop(thread_id, None)
                if self._active_queues.get(thread_id) is queue:
                    self._active_queues.pop(thread_id, None)
        finally:
            if not thread_lock.locked() and self._thread_locks.get(thread_id) is thread_lock:
                self._thread_locks.pop(thread_id, None)

    async def aclose(self) -> None:
        self.cancel()
        for plugin in self.plugins.plugins:
            close_fn = getattr(plugin, "aclose", None)
            if callable(close_fn):
                try:
                    res = close_fn()
                    if inspect.isawaitable(res):
                        await res
                except Exception:
                    pass
        # Cleanly close stateful subprocess-backed models (e.g. `claude:`, `google-ai:`)
        # before event-loop shutdown so async generators never tear down cross-task.
        for candidate in (self._model_override, getattr(self._agent, "model", None)):
            aexit = getattr(candidate, "__aexit__", None)
            if callable(aexit):
                try:
                    await aexit(None, None, None)
                except Exception:
                    pass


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
