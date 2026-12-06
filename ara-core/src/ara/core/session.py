"""Core Ara session runtime (`AraRuntime`) producing AG-UI 1.0 streams.

`AraRuntime` is the heart of `ara-core`: it owns the Pydantic AI `Agent`, workspace
backend, `Permissions`, `AskUser`, Dynamic Canvas, hot-reloadable `PluginRegistry`,
conversation history, and `AraAGUIAdapter`.

It is a thin *coordinator*: it holds the shared per-thread state and wires composed
collaborators from `ara.core.runtime` (journal, prompt queue, extension lifecycle,
Canvas service/tools/templates, surface actions, sessions, recovery, profiles, model
settings, commands, AskUser, runs, and turn production). Its public API forwards to
them via typed `delegate(...)` descriptors, so `runtime.stream_run(...)` etc. behave
exactly as before.

Interfaces (`ara-tui`, `ara serve` HTTP SSE, or future web UIs) simply consume the
`ag_ui.core.BaseEvent` stream `AraRuntime` yields.
"""

from __future__ import annotations

import asyncio
import contextvars
import os
# `time` is a documented test seam: `monkeypatch.setattr("ara.core.session.time", ...)`
# drives the turn/approval clock read by `ara.core.runtime.types.monotonic()`.
import time as time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from ag_ui.core import BaseEvent, CustomEvent
from pydantic_ai import Agent, CancellationToken
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model
from pydantic_ai_harness.ask_user import AskUserResponse
from pydantic_ai_harness.permissions import PermissionMode, Permissions

from ara.core.a2ui import ThreadSurfaceStore
from ara.core.canvas import ThreadSurfaceState
from ara.core.plugins import PluginGeneration, PluginRegistry, ReloadResult
from ara.core.protocol import (
    ASK_USER_EVENT_NAME,
    ASK_USER_RESOLVED_EVENT_NAME,
    CANVAS_ACTIVITY_EVENT_NAME,
    CANVAS_COMMIT_EVENT_NAME,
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
)
from ara.core.runtime.agui import (
    AraAGUIAdapter,
    AraAGUIEventStream,
    build_resume_entries,
    cancelled_run_history,
    close_user_cancelled_tool_calls,
)
from ara.core.runtime.ask_user import AskUserBroker
from ara.core.runtime.builtin_extension import BuiltinExtension
from ara.core.runtime.canvas_service import CanvasService
from ara.core.runtime.capabilities import RunCapabilities
from ara.core.runtime.canvas_tools import CanvasTools
from ara.core.runtime.commands import Commands
from ara.core.runtime.delegate import delegate
from ara.core.runtime.host import RuntimeHost, _CanvasMCPToolObserver, _RuntimeHost  # noqa: F401
from ara.core.runtime.journal import EventJournal
from ara.core.runtime.model_select import ModelSelector, discover_available_models
from ara.core.runtime.profiles import (  # noqa: F401 - private helpers re-exported for callers
    ThreadProfiles,
    _collect_agent_tool_names,
    _is_hard_read_only_agent,
    _iter_capabilities_recursive,
)
from ara.core.runtime.queue import PromptQueue
from ara.core.runtime.recovery import RunRecovery
from ara.core.runtime.reload import ExtensionLifecycle
from ara.core.runtime.runs import ThreadRuns
from ara.core.runtime.session_ops import SessionOps
from ara.core.runtime.surface_actions import SurfaceActions
from ara.core.runtime.template_service import CanvasTemplateService
from ara.core.runtime.thread_ops import ThreadOps
from ara.core.runtime.turn import TurnRunner
from ara.core.runtime.types import (
    REASONING_EFFORT_LABELS,
    REASONING_EFFORT_LEVELS,
    USER_CANCELLED_TOOL_RETURN_CONTENT,
    AgentProfile,
    AskUserOption,
    AskUserPrompt,
    AskUserQuestion,
    CompactResult,
    InterruptDecision,
    JournalRecord,
    ModelChoice,
    QueuedPrompt,
    WorktreeInfo,
    format_reasoning_effort,
    normalize_reasoning_effort,
)
from ara.core.sessions import SessionStore
from ara.perf import RuntimePerf
from ara.providers import format_model_display_name
from ara.state_paths import StateLayout, resolve_project_state_layout

lazy from ara.core.mcp_plugin import MCPServerConfig

__all__ = [
    "ASK_USER_EVENT_NAME",
    "ASK_USER_RESOLVED_EVENT_NAME",
    "CANVAS_ACTIVITY_EVENT_NAME",
    "CANVAS_COMMIT_EVENT_NAME",
    "JOURNAL_GAP_EVENT_NAME",
    "NOTICE_EVENT_NAME",
    "PLUGINS_RELOADED_EVENT_NAME",
    "QUEUE_UPDATED_EVENT_NAME",
    "REASONING_EFFORT_LABELS",
    "REASONING_EFFORT_LEVELS",
    "RUNTIME_SETTINGS_EVENT_NAME",
    "SESSION_DELETED_EVENT_NAME",
    "SESSION_UPDATED_EVENT_NAME",
    "STEER_DELIVERED_EVENT_NAME",
    "THREAD_STATUS_EVENT_NAME",
    "USER_CANCELLED_TOOL_RETURN_CONTENT",
    "USER_SUBMITTED_EVENT_NAME",
    "WAKEUP_EVENT_NAME",
    "AgentProfile",
    "AraAGUIAdapter",
    "AraAGUIEventStream",
    "AraRuntime",
    "AskUserOption",
    "AskUserPrompt",
    "AskUserQuestion",
    "CompactResult",
    "InterruptDecision",
    "JournalRecord",
    "ModelChoice",
    "QueuedPrompt",
    "RuntimeHost",
    "ThreadStatus",
    "WorktreeInfo",
    "build_resume_entries",
    "cancelled_run_history",
    "close_user_cancelled_tool_calls",
    "discover_available_models",
    "format_reasoning_effort",
    "normalize_reasoning_effort",
]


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
        # Composed collaborators (`ara.core.runtime`). Each holds a back-reference plus any
        # state private to its concern; cross-cutting per-thread state lives on the runtime below.
        self._events = EventJournal(self)
        self._queue = PromptQueue(self)
        self._extensions = ExtensionLifecycle(self)
        self._builtin = BuiltinExtension(self)
        self._canvas = CanvasService(self)
        self._templates = CanvasTemplateService(self)
        self._canvas_tools = CanvasTools(self)
        self._actions = SurfaceActions(self)
        self._sessions = SessionOps(self)
        self._thread_ops = ThreadOps(self)
        self._recovery = RunRecovery(self)
        self._profiles = ThreadProfiles(self)
        self._models = ModelSelector(self)
        self._commands = Commands(self)
        self._ask = AskUserBroker(self)
        self._runs = ThreadRuns(self)
        self._turns = TurnRunner(self)
        self._capabilities = RunCapabilities(self)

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
        self._default_profile = self._profiles.make_profile(
            default_agent_name or agent.name or "ara", default_agent_spec_path, agent,
            allow_extensions=self._allow_extensions,
        )
        self._core_extension = self._builtin.build_core_extension()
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
        from ara.core.canvas_bindings import CanvasActivityEvent, CanvasToolBindingExecutor
        from ara.core.canvas_presence import CanvasPresenceStore
        from ara.core.surface_runtime import SurfaceHandlerRunner

        self._surface_handler_runner = SurfaceHandlerRunner()
        self._canvas_presence = CanvasPresenceStore()

        def _publish_canvas_activity(tid: str, act_ev: CanvasActivityEvent) -> None:
            ev = CustomEvent(name=CANVAS_ACTIVITY_EVENT_NAME, value=act_ev.to_wire_value())
            self._record_journal_event(tid, ev)
            self.publish_event(ev, thread_id=tid)

        self._canvas_bindings = CanvasToolBindingExecutor(
            get_surface_lock=self._canvas.surface_lock,
            get_surface_state=self.get_surface_state,
            commit_surface_state=self._commit_surface_state,
            publish_activity=_publish_canvas_activity,
            resolve_mcp_tool=self._extensions.resolve_mcp_tool_for_canvas,
            invoke_mcp_tool=self._extensions.invoke_mcp_tool_for_canvas,
            run_monty_handler=self._surface_handler_runner.execute,
            record_user_event=self._canvas_presence.record_event,
            spawn_bg_task=self._spawn_bg_task,
        )
        self._mcp_tool_observer = _CanvasMCPToolObserver(self._canvas_bindings)
        self._deprecated_inline_replace_warned: set[str] = set()
        self._surface_issue_seq: int = 0
        self._a2ui_stores: dict[str, ThreadSurfaceStore] = {}
        self._extension_help_cap: Any | None = (
            self._builtin.build_extension_help_capability()
            if (self._allow_extensions and self._enable_ask_user)
            else None
        )

        if plugins is not None:
            self.plugins = plugins
            # Always ensure core `ara` extension (`/perf`, `/plugins`, `/trust`) is present.
            existing_builtins = list(self.plugins.builtins)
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
            builtins = self._extensions.build_managed_builtins()
            self.plugins = PluginRegistry.for_workspace(
                self.workspace_dir, builtins=builtins
            )
        self.plugins.reload(base_tool_names=self._base_agent_tool_names)
        self._extensions.bind_generation_hosts(self.plugins.current)

        self._model_override: Model | None = None
        self._model_label: str = "default"
        self._context_window: int | None = None
        self._models.init_model(model)
        self._reasoning_effort: str | None = self._models.detect_default_reasoning_effort()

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

    def resolve_thread_profile(self, thread_id: str, *, requested_agent: str | None = None) -> AgentProfile:
        """Resolve (and validate any `requested_agent` for) the agent profile serving `thread_id`."""
        return self._resolve_thread_profile(thread_id, requested_agent=requested_agent)

    @property
    def last_seq(self) -> int:
        return self._events.last_seq

    def _spawn_bg_task(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, context=contextvars.Context())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    def quiescence_reasons(self) -> list[str]:
        activity = {
            "turns": self._active_queues or self._producer_tasks or self._detached_run_tasks,
            "thread locks": any(lock.locked() for lock in self._thread_locks.values()),
            "prompts": self._queue.has_pending(),
            "approvals": self._thread_pending_interrupts,
            "questions": self._pending_ask_futures,
            "lifecycles": self._inflight_lifecycle_tasks,
            "extensions": self._extensions.extensions_have_pending_work(),
            "background tasks": self._bg_tasks,
        }
        return [name for name, busy in activity.items() if busy]

    @property
    def active_thread_ids(self) -> list[str]:
        """Thread IDs currently executing a turn inside this runtime."""
        return list(self._active_queues.keys())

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

    @property
    def permission_mode(self) -> PermissionMode:
        return self._permission_mode

    @property
    def session_store(self) -> SessionStore | None:
        return self._session_store

    def reset(self) -> None:
        self._thread_pending_interrupts.pop(self._thread_id, None)
        self._thread_interrupt_ended_at.pop(self._thread_id, None)
        self.message_history.clear()
        self._thread_id = str(uuid4())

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

    async def aclose(self) -> None:
        """Shut down in a fixed order (verified by TLA+ `ExtensionReload` for the extension steps).

        1. Mark closed and cancel turns, detached runs, and pending AskUser futures.
        2. Cancel and drain in-flight `start()` / `request_reload()` lifecycle tasks.
        3. Cancel background retire/event tasks *before* sweeping lifespans.
        4. Stop every current, retired, and in-flight extension lifespan exactly once.
        5. Drop Canvas caches and close stateful subprocess-backed models.
        """
        self._closed = True
        self.cancel()
        current_task = asyncio.current_task()
        await self._runs.shutdown(current_task)
        await self._extensions.cancel_inflight_lifecycles(current_task)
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
        await self._extensions.shutdown_sweep()
        await self._canvas.aclose()
        await self._models.aclose()

    # ── Delegated API (composed collaborators in `ara.core.runtime`) ──────────

    # EventJournal (`journal.py`)
    _record_journal_event = delegate("_events", EventJournal.record_journal_event)
    thread_status = delegate("_events", EventJournal.thread_status)
    thread_run_started_at = delegate("_events", EventJournal.thread_run_started_at)
    thread_statuses = delegate("_events", EventJournal.thread_statuses)
    journal_since = delegate("_events", EventJournal.journal_since)
    add_journal_subscriber = delegate("_events", EventJournal.add_journal_subscriber)
    remove_journal_subscriber = delegate("_events", EventJournal.remove_journal_subscriber)
    add_reload_listener = delegate("_events", EventJournal.add_reload_listener)
    remove_reload_listener = delegate("_events", EventJournal.remove_reload_listener)
    add_event_listener = delegate("_events", EventJournal.add_event_listener)
    remove_event_listener = delegate("_events", EventJournal.remove_event_listener)
    add_wakeup_listener = delegate("_events", EventJournal.add_wakeup_listener)
    remove_wakeup_listener = delegate("_events", EventJournal.remove_wakeup_listener)
    broadcast_event = delegate("_events", EventJournal.broadcast_event)
    publish_event = delegate("_events", EventJournal.publish_event)
    trigger_wakeup = delegate("_events", EventJournal.trigger_wakeup)

    # PromptQueue (`queue.py`)
    list_queue = delegate("_queue", PromptQueue.list_queue)
    enqueue_prompt = delegate("_queue", PromptQueue.enqueue_prompt)
    update_queued_prompt = delegate("_queue", PromptQueue.update_queued_prompt)
    delete_queued_prompt = delegate("_queue", PromptQueue.delete_queued_prompt)
    pop_next_queued_prompt = delegate("_queue", PromptQueue.pop_next_queued_prompt)
    _pop_next_queued_prompt = pop_next_queued_prompt

    # ExtensionLifecycle (`reload.py`)
    _start_generation = delegate("_extensions", ExtensionLifecycle.start_generation)
    start = delegate("_extensions", ExtensionLifecycle.start)
    request_reload = delegate("_extensions", ExtensionLifecycle.request_reload)
    _active_mcp_state = delegate("_extensions", ExtensionLifecycle.active_mcp_state)

    # CanvasService (`canvas_service.py`)
    get_surface_state = delegate("_canvas", CanvasService.get_surface_state)
    _commit_surface_state = delegate("_canvas", CanvasService.commit_surface_state)
    _reconcile_surfaces_after_reload = delegate("_canvas", CanvasService.reconcile_surfaces_after_reload)
    user_promote_surface = delegate("_canvas", CanvasService.user_promote_surface)
    user_arrange_canvas = delegate("_canvas", CanvasService.user_arrange_canvas)
    user_create_canvas_page = delegate("_canvas", CanvasService.user_create_canvas_page)
    user_rename_canvas_page = delegate("_canvas", CanvasService.user_rename_canvas_page)
    user_reorder_canvas_pages = delegate("_canvas", CanvasService.user_reorder_canvas_pages)
    user_remove_canvas_page = delegate("_canvas", CanvasService.user_remove_canvas_page)
    user_move_tile_to_page = delegate("_canvas", CanvasService.user_move_tile_to_page)
    user_reset_layout = delegate("_canvas", CanvasService.user_reset_layout)
    user_dismiss_surface = delegate("_canvas", CanvasService.user_dismiss_surface)
    user_restore_surface = delegate("_canvas", CanvasService.user_restore_surface)
    update_canvas_presence = delegate("_canvas", CanvasService.update_canvas_presence)
    user_patch_surface_data = delegate("_canvas", CanvasService.user_patch_surface_data)

    # CanvasTemplateService (`template_service.py`)
    list_canvas_templates = delegate("_templates", CanvasTemplateService.list_canvas_templates)
    get_canvas_template = delegate("_templates", CanvasTemplateService.get_canvas_template)
    apply_canvas_template = delegate("_templates", CanvasTemplateService.apply_canvas_template)
    save_canvas_template = delegate("_templates", CanvasTemplateService.save_canvas_template)
    delete_canvas_template = delegate("_templates", CanvasTemplateService.delete_canvas_template)

    # CanvasTools (`canvas_tools.py`)
    _build_canvas_capability = delegate("_canvas_tools", CanvasTools.build_canvas_capability)

    # SurfaceActions (`surface_actions.py`)
    verify_action = delegate("_actions", SurfaceActions.verify_action)
    validate_extension_action = verify_action
    dispatch_action = delegate("_actions", SurfaceActions.dispatch_action)
    dispatch_model_surface_action = delegate("_actions", SurfaceActions.dispatch_model_surface_action)

    # SessionOps (`session_ops.py`)
    save_session = delegate("_sessions", SessionOps.save_session)
    list_sessions = delegate("_sessions", SessionOps.list_sessions)
    get_session = delegate("_sessions", SessionOps.get_session)
    create_session = delegate("_sessions", SessionOps.create_session)
    create_session_async = delegate("_sessions", SessionOps.create_session_async)
    update_session = delegate("_sessions", SessionOps.update_session)
    delete_session = delegate("_sessions", SessionOps.delete_session)
    delete_session_async = delegate("_sessions", SessionOps.delete_session_async)
    list_turns = delegate("_sessions", SessionOps.list_turns)
    fork_session = delegate("_sessions", SessionOps.fork_session)
    snapshot_event = delegate("_sessions", SessionOps.snapshot_event)
    resume_session = delegate("_sessions", SessionOps.resume_session)
    resume_latest = delegate("_sessions", SessionOps.resume_latest)
    get_thread_snapshot = delegate("_sessions", SessionOps.get_thread_snapshot)

    # ThreadOps (`thread_ops.py`)
    compact_thread = delegate("_thread_ops", ThreadOps.compact_thread)
    export_thread = delegate("_thread_ops", ThreadOps.export_thread)
    create_thread_worktree = delegate("_thread_ops", ThreadOps.create_thread_worktree)

    # RunRecovery (`recovery.py`)
    ensure_thread_reconciled = delegate("_recovery", RunRecovery.ensure_thread_reconciled)
    _new_step_store = delegate("_recovery", RunRecovery.new_step_store)
    _try_acquire_session_run_lock = delegate("_recovery", RunRecovery.try_acquire_session_run_lock)
    _release_session_run_lock = delegate("_recovery", RunRecovery.release_session_run_lock)

    # ThreadProfiles (`profiles.py`)
    owned_session = delegate("_profiles", ThreadProfiles.owned_session)
    context_location = delegate("_profiles", ThreadProfiles.context_location)
    workspace_for = delegate("_profiles", ThreadProfiles.workspace_for)
    _resolve_thread_profile = delegate("_profiles", ThreadProfiles.resolve_thread_profile)

    # ModelSelector (`model_select.py`)
    set_reasoning_effort = delegate("_models", ModelSelector.set_reasoning_effort)
    _build_run_model_settings = delegate("_models", ModelSelector.build_run_model_settings)
    set_permission_mode = delegate("_models", ModelSelector.set_permission_mode)
    set_model = delegate("_models", ModelSelector.set_model)
    _resolve_run_model = delegate("_models", ModelSelector.resolve_run_model)
    discover_models = delegate("_models", ModelSelector.discover_models)

    # Commands (`commands.py`)
    status_chips = delegate("_commands", Commands.status_chips)
    status_snapshot_event = delegate("_commands", Commands.status_snapshot_event)
    resolve_command = delegate("_commands", Commands.resolve_command)
    commands = delegate("_commands", Commands.commands)
    list_commands = delegate("_commands", Commands.list_commands)
    describe_plugins = delegate("_commands", Commands.describe_plugins)
    describe_plugin_errors = delegate("_commands", Commands.describe_plugin_errors)
    untrusted_workspace_items = delegate("_commands", Commands.untrusted_workspace_items)
    execute_command = delegate("_commands", Commands.execute_command)

    # AskUserBroker (`ask_user.py`)
    answer_ask_user = delegate("_ask", AskUserBroker.answer_ask_user)
    _answer_ask_user = delegate("_ask", AskUserBroker.ask)

    # ThreadRuns (`runs.py`)
    _lock_for_thread = delegate("_runs", ThreadRuns.lock_for_thread)
    start_thread_run = delegate("_runs", ThreadRuns.start_thread_run)
    stream_run = delegate("_runs", ThreadRuns.stream_run)
    cancel = delegate("_runs", ThreadRuns.cancel)
    is_active_run = delegate("_runs", ThreadRuns.is_active_run)
    verify_and_consume_client_run = delegate("_runs", ThreadRuns.verify_and_consume_client_run)
    wait_for_detached_runs = delegate("_runs", ThreadRuns.wait_for_detached_runs)

    # RunCapabilities (`capabilities.py`)
    runtime_capabilities = delegate("_capabilities", RunCapabilities.runtime_capabilities)

    # TurnRunner (`turn.py`)
    _produce_turn = delegate("_turns", TurnRunner.produce_turn)
