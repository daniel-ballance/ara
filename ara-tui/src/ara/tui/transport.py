"""Thin AG-UI 1.0 client transports for `ara-tui`.

  - `InProcessAGUITransport`: embeds `ara.core.AraRuntime` directly in-process.
  - `HttpAGUITransport`: connects over `httpx2` SSE to `ara serve` (or any AG-UI 1.0 server).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Literal, TYPE_CHECKING, Any, Protocol
from urllib.parse import quote, urlencode, urljoin, urlsplit
from uuid import uuid4

from ag_ui.core import (
    AssistantMessage,
    BaseEvent,
    Event,
    FunctionCall,
    InputContent,
    MessagesSnapshotEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCall,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
    ToolMessage,
    UserMessage,
)
from pydantic import TypeAdapter

if TYPE_CHECKING:
    from pydantic_ai import Agent
    from pydantic_ai.models import Model
    from pydantic_ai_harness.permissions import PermissionMode

from ara.providers._http import create_async_http_client
from ara.telemetry import (
    inject_trace_headers,
    record_span_cancelled,
    record_span_error,
    record_span_ok,
    start_active_span,
)
from ara.core.attachments import UserMessageContent
from ara.core import (
    AraRuntime,
    CommandSpec,
    InterruptDecision,
    ModelChoice,
    PluginRegistry,
    PluginSummary,
    ReloadResult,
    SessionStore,
    SessionSummary,
    StatusChip,
    build_resume_entries,
)

_AGUI_EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(Event)
logger = logging.getLogger("ara.tui.transport")


class AGUITransport(Protocol):
    """Protocol consumed by `ara-tui` for both in-process and HTTP `ara-core` runtimes."""

    @property
    def thread_id(self) -> str: ...

    @property
    def model_label(self) -> str: ...

    @property
    def context_window(self) -> int | None: ...

    def stream_run(
        self,
        prompt: UserMessageContent | None = None,
        *,
        resume: list[InterruptDecision] | None = None,
        forwarded_props: dict[str, Any] | None = None,
    ) -> AsyncIterator[BaseEvent]: ...

    def cancel(self) -> None: ...

    def answer_ask_user(
        self,
        request_id: str,
        answers: dict[str, list[str]],
        custom_answers: dict[str, str] | None = None,
        *,
        cancelled: bool = False,
    ) -> None: ...

    def set_model(self, model_ref: str) -> str: ...

    def reset(self) -> None: ...

    async def aclose(self) -> None: ...

    # Optional core-plugin/command hooks (supported by `InProcessAGUITransport` and `ara serve`)
    def list_commands(self) -> list[CommandSpec]: ...

    def describe_plugins(self) -> list[PluginSummary]: ...

    def status_chips(self) -> list[StatusChip]: ...

    def execute_command(self, raw: str) -> AsyncIterator[BaseEvent]: ...

    def dispatch_action(
        self,
        surface_id: str,
        action_name: str,
        *,
        source_component_id: str = "root",
        timestamp: str | None = None,
        context: dict[str, Any] | None = None,
        user_message: str | None = None,
    ) -> AsyncIterator[BaseEvent]: ...

    async def start(self) -> None: ...

    async def reload_plugins(self) -> ReloadResult: ...


class InProcessAGUITransport:
    """Thin in-process transport wrapping `ara.core.AraRuntime`."""

    def __init__(
        self,
        agent: Agent[Any, Any] | None = None,
        *,
        runtime: AraRuntime | None = None,
        model: str | Model | None = None,
        workspace_dir: Path | None = None,
        permission_mode: PermissionMode = "auto",
        plugins: PluginRegistry | None = None,
        session_store: SessionStore | None = None,
        enable_persistence: bool = False,
        enable_workspace: bool = True,
        enable_permissions: bool = True,
        enable_ask_user: bool = True,
        enable_a2ui: bool = True,
        thread_id: str | None = None,
        project_mode: Literal["code", "chat"] = "code",
        state_dir: Path | None = None,
        default_agent_spec_path: Path | None = None,
    ) -> None:
        if runtime is not None:
            self.runtime = runtime
        elif agent is not None:
            self.runtime = AraRuntime(
                agent,
                model=model,
                workspace_dir=workspace_dir,
                permission_mode=permission_mode,
                plugins=plugins,
                session_store=session_store,
                enable_persistence=enable_persistence,
                enable_workspace=enable_workspace,
                enable_permissions=enable_permissions,
                enable_ask_user=enable_ask_user,
                enable_a2ui=enable_a2ui,
                thread_id=thread_id, project_mode=project_mode, state_dir=state_dir,
                default_agent_spec_path=default_agent_spec_path,
            )
        else:
            raise ValueError("Pass either `agent` or `runtime` to InProcessAGUITransport.")

    @property
    def agent_name(self) -> str:
        return self.runtime.agent_name

    @property
    def thread_id(self) -> str:
        return self.runtime.thread_id

    @property
    def model_label(self) -> str:
        return self.runtime.model_label

    @property
    def model_display_name(self) -> str:
        return self.runtime.model_display_name

    @property
    def reasoning_effort(self) -> str | None:
        return self.runtime.reasoning_effort

    @property
    def context_window(self) -> int | None:
        return self.runtime.context_window

    @property
    def permission_mode(self) -> PermissionMode:
        return self.runtime.permission_mode

    @property
    def is_read_only_agent(self) -> bool:
        return bool(getattr(self.runtime, "_is_read_only_agent", False))

    def set_permission_mode(self, mode: PermissionMode) -> None:
        self.runtime.set_permission_mode(mode)

    async def enqueue_prompt(
        self,
        text: str = "",
        *,
        kind: str = "steer",
        content: Sequence[InputContent] | None = None,
    ) -> Any:
        k = "steer" if kind == "steer" else "followUp"
        return self.runtime.enqueue_prompt(
            self.runtime.thread_id, text, kind=k, content=content  # type: ignore[arg-type]
        )

    def pop_next_queued(self) -> UserMessageContent | None:
        entry = self.runtime._pop_next_queued_prompt(self.runtime.thread_id)
        if entry is None:
            return None
        return entry.content if entry.content else entry.text

    async def list_turns(self) -> list[Any]:
        return self.runtime.list_turns(self.runtime.thread_id)

    async def compact(self, *, focus: str | None = None) -> tuple[Any, MessagesSnapshotEvent]:
        return await self.runtime.compact_thread(self.runtime.thread_id, focus=focus)

    async def export_transcript(self, *, fmt: str = "html") -> tuple[str, str, str]:
        f = "jsonl" if fmt == "jsonl" else "html"
        return self.runtime.export_thread(self.runtime.thread_id, fmt=f)  # type: ignore[arg-type]

    def set_reasoning_effort(self, effort: str | bool | None) -> str | None:
        return self.runtime.set_reasoning_effort(effort)

    def set_model(self, model_ref: str) -> str:
        return self.runtime.set_model(model_ref)

    def reset(self) -> None:
        self.runtime.reset()

    def cancel(self) -> None:
        self.runtime.cancel()

    def answer_ask_user(
        self,
        request_id: str,
        answers: dict[str, list[str]],
        custom_answers: dict[str, str] | None = None,
        *,
        cancelled: bool = False,
    ) -> None:
        self.runtime.answer_ask_user(
            request_id, answers, custom_answers, cancelled=cancelled
        )

    def list_commands(self) -> list[CommandSpec]:
        return self.runtime.list_commands()

    def describe_plugins(self) -> list[PluginSummary]:
        return self.runtime.describe_plugins()

    def status_chips(self) -> list[StatusChip]:
        return self.runtime.status_chips()

    def stream_run(
        self,
        prompt: UserMessageContent | None = None,
        *,
        resume: list[InterruptDecision] | None = None,
        forwarded_props: dict[str, Any] | None = None,
    ) -> AsyncIterator[BaseEvent]:
        return self.runtime.stream_run(
            prompt,
            resume=resume,
            forwarded_props=forwarded_props,
        )

    async def start(self) -> None:
        await self.runtime.start()

    def execute_command(self, raw: str) -> AsyncIterator[BaseEvent]:
        return self.runtime.execute_command(raw)

    def dispatch_action(
        self,
        surface_id: str,
        action_name: str,
        *,
        source_component_id: str = "root",
        timestamp: str | None = None,
        context: dict[str, Any] | None = None,
        user_message: str | None = None,
    ) -> AsyncIterator[BaseEvent]:
        return self.runtime.dispatch_action(
            surface_id,
            action_name,
            source_component_id=source_component_id,
            timestamp=timestamp,
            context=context,
            user_message=user_message,
            thread_id=self.runtime.thread_id,
        )

    async def reload_plugins(self) -> ReloadResult:
        return await self.runtime.request_reload()

    async def list_sessions(
        self,
        *,
        all_workspaces: bool = False,
        query: str | None = None,
        limit: int = 50,
    ) -> list[SessionSummary]:
        return self.runtime.list_sessions(
            all_workspaces=all_workspaces, query=query, limit=limit
        )

    async def fork_session(
        self, *, title: str | None = None, turn_index: int | None = None
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        return self.runtime.fork_session(title=title, turn_index=turn_index)

    async def delete_session(self, session_id: str) -> bool:
        return self.runtime.delete_session(session_id)

    async def resume_session(
        self, session_id: str
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        return self.runtime.resume_session(session_id)

    async def resume_latest(
        self, *, all_workspaces: bool = False
    ) -> tuple[SessionSummary, MessagesSnapshotEvent] | None:
        return self.runtime.resume_latest(all_workspaces=all_workspaces)

    async def discover_models(self) -> list[ModelChoice]:
        return await self.runtime.discover_models()

    async def get_surfaces(self) -> dict[str, Any] | None:
        return self.runtime.get_surface_state(self.runtime.thread_id).to_client_projection()

    async def promote_surface(self, instance_id: str) -> dict[str, Any] | None:
        commit, _rec = await self.runtime.user_promote_surface(self.runtime.thread_id, instance_id)
        return commit.to_wire_value() if commit is not None else None

    async def arrange_canvas(self, order: list[str]) -> dict[str, Any] | None:
        commit = await self.runtime.user_arrange_canvas(self.runtime.thread_id, order=order)
        return commit.to_wire_value() if commit is not None else None

    async def dismiss_surface(self, instance_id: str) -> dict[str, Any] | None:
        commit, _undo = await self.runtime.user_dismiss_surface(self.runtime.thread_id, instance_id)
        return commit.to_wire_value() if commit is not None else None

    async def trigger_surface_action(
        self,
        instance_id: str,
        surface_id: str,
        action_id: str,
        *,
        label: str = "",
        payload: dict[str, Any] | None = None,
        data_model: dict[str, Any] | None = None,
        source_component_id: str = "root",
        timestamp: str | None = None,
        user_message: str | None = None,
    ) -> dict[str, Any]:
        return await self.runtime.dispatch_model_surface_action(
            self.runtime.thread_id,
            instance_id,
            action_id,
            label=label or user_message or action_id,
            payload=payload,
            data_model=data_model,
            start_run=False,
            surface_id=surface_id,
            source_component_id=source_component_id,
            timestamp=timestamp,
        )

    async def aclose(self) -> None:
        await self.runtime.aclose()


class _RemoteHistoryRecorder:
    """Tracks AG-UI messages (assistant text, tool calls, tool results, snapshots) for stateless HTTP servers."""

    def __init__(self, messages: list[Any]) -> None:
        self._messages = messages
        self._text_buffers: dict[str, list[str]] = {}
        self._tool_buffers: dict[str, tuple[str, list[str], str | None]] = {}
        self._assistants_by_id: dict[str, AssistantMessage] = {}

    def observe(self, event: BaseEvent) -> None:
        match event:
            case MessagesSnapshotEvent():
                self._messages[:] = list(event.messages)
                self._assistants_by_id.clear()

            case TextMessageStartEvent():
                self._text_buffers.setdefault(event.message_id, [])

            case TextMessageContentEvent():
                self._text_buffers.setdefault(event.message_id, []).append(event.delta)

            case TextMessageEndEvent():
                chunks = self._text_buffers.pop(event.message_id, None)
                if chunks is not None:
                    content = "".join(chunks)
                    existing = self._assistants_by_id.get(event.message_id)
                    if existing is not None:
                        existing.content = content
                    elif content:
                        msg = AssistantMessage(
                            id=event.message_id,
                            role="assistant",
                            content=content,
                        )
                        self._messages.append(msg)
                        self._assistants_by_id[event.message_id] = msg

            case ToolCallStartEvent():
                self._tool_buffers[event.tool_call_id] = (
                    event.tool_call_name,
                    [],
                    event.parent_message_id,
                )

            case ToolCallArgsEvent():
                buf = self._tool_buffers.get(event.tool_call_id)
                if buf is not None:
                    buf[1].append(event.delta)

            case ToolCallEndEvent():
                buf = self._tool_buffers.pop(event.tool_call_id, None)
                if buf is not None:
                    tool_name, arg_chunks, parent_id = buf
                    call = ToolCall(
                        id=event.tool_call_id,
                        type="function",
                        function=FunctionCall(name=tool_name, arguments="".join(arg_chunks)),
                    )
                    msg_id = parent_id or f"asst-{event.tool_call_id}"
                    parent = self._assistants_by_id.get(msg_id)
                    if parent is None:
                        parent = AssistantMessage(id=msg_id, role="assistant", tool_calls=[call])
                        self._messages.append(parent)
                        self._assistants_by_id[msg_id] = parent
                    else:
                        parent.tool_calls = [*(parent.tool_calls or []), call]

            case ToolCallResultEvent():
                self._messages.append(
                    ToolMessage(
                        id=event.message_id,
                        role="tool",
                        tool_call_id=event.tool_call_id,
                        content=event.content,
                    )
                )

            case _:
                pass


class HttpAGUITransport:
    """Connect `ara-tui` to `ara serve` or any external AG-UI 1.0 HTTP SSE endpoint via `httpx2`."""

    def __init__(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        token: str | None = None,
        thread_id: str | None = None,
        client: Any | None = None,
    ) -> None:
        self._url = url
        self._base_url = url.rsplit("/", 1)[0] + "/" if "/" in url else url
        self._headers = dict(headers or {})
        if token and not any(k.lower() == "authorization" for k in self._headers):
            self._headers["Authorization"] = f"Bearer {token}"
        self._thread_id = thread_id or str(uuid4())
        self._messages: list[Any] = []
        self._owns_client = client is None
        self._client = client if client is not None else create_async_http_client(timeout=None)
        self._active_task: asyncio.Task[None] | None = None
        self._aux_tasks: set[asyncio.Task[Any]] = set()
        self.agent_name: str | None = None
        self._remote_model: str | None = None
        self._remote_model_display_name: str | None = None
        self._remote_reasoning_effort: str | None = None
        self._remote_permission_mode: PermissionMode = "auto"
        self._remote_context_window: int | None = None
        self._remote_commands: list[CommandSpec] = []
        self._remote_plugins: list[PluginSummary] = []
        self._remote_chips: list[StatusChip] = []
        self._remote_surfaces: dict[str, Any] | None = None

    @property
    def thread_id(self) -> str:
        return self._thread_id

    @property
    def model_label(self) -> str:
        return self._remote_model or f"remote:{self._url}"

    @property
    def model_display_name(self) -> str | None:
        return self._remote_model_display_name

    @property
    def reasoning_effort(self) -> str | None:
        return self._remote_reasoning_effort

    @property
    def permission_mode(self) -> PermissionMode:
        return self._remote_permission_mode

    @property
    def context_window(self) -> int | None:
        return self._remote_context_window

    async def sync_metadata(self) -> None:
        """Best-effort fetch of `/health` from `ara serve` (silently skipped for generic AG-UI servers)."""
        try:
            resp = await self._client.get(urljoin(self._base_url, "health"), headers=self._headers)
        except Exception:
            return
        if resp.status_code != 200:
            return
        try:
            data = resp.json()
        except Exception:
            return
        if isinstance(data, dict):
            if isinstance(data.get("agentName"), str):
                self.agent_name = data["agentName"]
            if isinstance(data.get("model"), str):
                self._remote_model = data["model"]
            if isinstance(data.get("modelDisplayName"), str):
                self._remote_model_display_name = data["modelDisplayName"]
            self.apply_runtime_settings(data)
            if isinstance(data.get("contextWindow"), int):
                self._remote_context_window = data["contextWindow"]
            self._remote_commands = [
                CommandSpec.model_validate(c)
                for c in (data.get("commands") or [])
                if isinstance(c, dict)
            ]
            self._remote_plugins = [
                PluginSummary.model_validate(p)
                for p in (data.get("plugins") or [])
                if isinstance(p, dict)
            ]
            self._remote_chips = [
                StatusChip.model_validate(c)
                for c in (data.get("statusChips") or [])
                if isinstance(c, dict)
            ]

    def apply_runtime_settings(self, settings: Any) -> None:
        if not isinstance(settings, dict):
            return
        effort = settings.get("reasoningEffort")
        if "reasoningEffort" in settings:
            self._remote_reasoning_effort = effort if isinstance(effort, str) else None
        mode = settings.get("permissionMode")
        if mode in ("auto", "full", "read-only"):
            self._remote_permission_mode = mode

    def list_commands(self) -> list[CommandSpec]:
        return list(self._remote_commands)

    def describe_plugins(self) -> list[PluginSummary]:
        return list(self._remote_plugins)

    def status_chips(self) -> list[StatusChip]:
        return list(self._remote_chips)

    def set_model(self, model_ref: str) -> str:
        raise ValueError("Use `switch_model()` for remote AG-UI endpoints.")

    async def switch_model(self, model_ref: str) -> str:
        body = TypeAdapter(dict[str, str]).dump_json({"model": model_ref}).decode("utf-8")
        headers = {"Content-Type": "application/json", **self._headers}
        inject_trace_headers(headers)
        resp = await self._client.post(
            urljoin(self._base_url, "model"),
            content=body,
            headers=headers,
        )
        if resp.status_code != 200:
            raise ValueError(f"Remote model switch failed (HTTP {resp.status_code}): {resp.text}")
        data = resp.json()
        if isinstance(data.get("model"), str):
            self._remote_model = data["model"]
        if isinstance(data.get("modelDisplayName"), str):
            self._remote_model_display_name = data["modelDisplayName"]
        if "reasoningEffort" in data:
            eff = data.get("reasoningEffort")
            self._remote_reasoning_effort = eff if isinstance(eff, str) else None
        ctx_win = data.get("contextWindow")
        self._remote_context_window = ctx_win if isinstance(ctx_win, int) else None
        return self.model_label

    async def switch_reasoning_effort(self, effort: str | None) -> str | None:
        body = TypeAdapter(dict[str, str | None]).dump_json({"effort": effort}).decode("utf-8")
        headers = {"Content-Type": "application/json", **self._headers}
        inject_trace_headers(headers)
        resp = await self._client.post(
            urljoin(self._base_url, "reasoning"),
            content=body,
            headers=headers,
        )
        if resp.status_code != 200:
            raise ValueError(
                f"Remote reasoning effort update failed (HTTP {resp.status_code}): {resp.text}"
            )
        data = resp.json()
        eff = data.get("reasoningEffort")
        self._remote_reasoning_effort = eff if isinstance(eff, str) else None
        return self._remote_reasoning_effort

    async def switch_permission_mode(self, mode: PermissionMode) -> PermissionMode:
        body = TypeAdapter(dict[str, str]).dump_json({"mode": mode}).decode("utf-8")
        headers = {"Content-Type": "application/json", **self._headers}
        inject_trace_headers(headers)
        resp = await self._client.post(
            urljoin(self._base_url, "permission-mode"),
            content=body,
            headers=headers,
        )
        if resp.status_code != 200:
            raise ValueError(
                f"Remote permission mode update failed (HTTP {resp.status_code}): {resp.text}"
            )
        data = resp.json()
        updated = data.get("permissionMode")
        if updated in ("auto", "full", "read-only"):
            self._remote_permission_mode = updated
        return self._remote_permission_mode

    async def discover_models(self) -> list[ModelChoice]:
        try:
            resp = await self._client.get(urljoin(self._base_url, "models"), headers=self._headers)
        except Exception:
            return []
        if resp.status_code != 200:
            return []
        data = resp.json()
        return [
            ModelChoice.model_validate(item)
            for item in (data.get("models") or [])
            if isinstance(item, dict)
        ]

    async def list_sessions(
        self,
        *,
        all_workspaces: bool = False,
        query: str | None = None,
        limit: int = 50,
    ) -> list[SessionSummary]:
        params: dict[str, str] = {}
        if all_workspaces:
            params["all"] = "true"
        if query and query.strip():
            params["query"] = query.strip()
        suffix = f"sessions?{urlencode(params)}" if params else "sessions"
        resp = await self._client.get(urljoin(self._base_url, suffix), headers=self._headers)
        resp.raise_for_status()
        data = resp.json()
        sessions = [
            SessionSummary.model_validate(item)
            for item in (data.get("sessions") or [])
            if isinstance(item, dict)
        ]
        return sessions[:limit]

    async def fork_session(
        self, *, title: str | None = None, turn_index: int | None = None
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        payload: dict[str, Any] = {"session_id": self._thread_id}
        if title:
            payload["title"] = title
        if turn_index is not None:
            payload["turn_index"] = turn_index
        body = TypeAdapter(dict[str, Any]).dump_json(payload).decode("utf-8")
        headers = {"Content-Type": "application/json", **self._headers}
        inject_trace_headers(headers)
        resp = await self._client.post(
            urljoin(self._base_url, "sessions/fork"),
            content=body,
            headers=headers,
        )
        if resp.status_code != 200:
            raise ValueError(f"Remote fork failed (HTTP {resp.status_code}): {resp.text}")
        data = resp.json()
        summary = SessionSummary.model_validate(data["summary"])
        snapshot = MessagesSnapshotEvent.model_validate(data["snapshot"])
        if isinstance(data.get("model"), str):
            self._remote_model = data["model"]
        if isinstance(data.get("modelDisplayName"), str):
            self._remote_model_display_name = data["modelDisplayName"]
        if "reasoningEffort" in data:
            eff = data.get("reasoningEffort")
            self._remote_reasoning_effort = eff if isinstance(eff, str) else None
        if isinstance(data.get("contextWindow"), int):
            self._remote_context_window = data["contextWindow"]
        self._thread_id = summary.session_id
        self._messages[:] = list(snapshot.messages)
        self._remote_surfaces = data.get("surfaces") if isinstance(data.get("surfaces"), dict) else None
        return summary, snapshot

    async def delete_session(self, session_id: str) -> bool:
        encoded_id = quote(session_id, safe="")
        resp = await self._client.delete(
            urljoin(self._base_url, f"sessions/{encoded_id}"),
            headers=self._headers,
        )
        return resp.status_code == 200

    async def resume_session(
        self, session_id: str
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        encoded_id = quote(session_id, safe="")
        headers = dict(self._headers)
        inject_trace_headers(headers)
        resp = await self._client.post(
            urljoin(self._base_url, f"sessions/{encoded_id}/resume"),
            headers=headers,
        )
        if resp.status_code != 200:
            raise ValueError(f"Remote resume failed (HTTP {resp.status_code}): {resp.text}")
        data = resp.json()
        summary = SessionSummary.model_validate(data["summary"])
        snapshot = MessagesSnapshotEvent.model_validate(data["snapshot"])
        if isinstance(data.get("model"), str):
            self._remote_model = data["model"]
        if isinstance(data.get("modelDisplayName"), str):
            self._remote_model_display_name = data["modelDisplayName"]
        if "reasoningEffort" in data:
            eff = data.get("reasoningEffort")
            self._remote_reasoning_effort = eff if isinstance(eff, str) else None
        if isinstance(data.get("contextWindow"), int):
            self._remote_context_window = data["contextWindow"]
        self._thread_id = summary.session_id
        self._messages[:] = list(snapshot.messages)
        self._remote_surfaces = data.get("surfaces") if isinstance(data.get("surfaces"), dict) else None
        return summary, snapshot

    async def get_surfaces(self) -> dict[str, Any] | None:
        if self._remote_surfaces is not None:
            cached = self._remote_surfaces
            self._remote_surfaces = None
            return cached
        encoded = quote(self._thread_id, safe="")
        resp = await self._client.get(
            urljoin(self._base_url, f"threads/{encoded}/surfaces"),
            headers=self._headers,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        return data if isinstance(data, dict) else None

    async def promote_surface(self, instance_id: str) -> dict[str, Any] | None:
        encoded_tid = quote(self._thread_id, safe="")
        encoded_iid = quote(instance_id, safe="")
        headers = {"Content-Type": "application/json", **self._headers}
        resp = await self._client.post(
            urljoin(self._base_url, f"threads/{encoded_tid}/surfaces/{encoded_iid}/promote"),
            content="{}",
            headers=headers,
        )
        if resp.status_code != 200:
            raise ValueError(f"Promote failed (HTTP {resp.status_code}): {resp.text}")
        data = resp.json()
        return data.get("commit") if isinstance(data, dict) else None

    async def arrange_canvas(self, order: list[str]) -> dict[str, Any] | None:
        encoded_tid = quote(self._thread_id, safe="")
        body = TypeAdapter(dict[str, Any]).dump_json({"order": order}).decode("utf-8")
        headers = {"Content-Type": "application/json", **self._headers}
        resp = await self._client.post(
            urljoin(self._base_url, f"threads/{encoded_tid}/surfaces/arrange"),
            content=body,
            headers=headers,
        )
        if resp.status_code != 200:
            raise ValueError(f"Arrange failed (HTTP {resp.status_code}): {resp.text}")
        data = resp.json()
        return data.get("commit") if isinstance(data, dict) else None

    async def dismiss_surface(self, instance_id: str) -> dict[str, Any] | None:
        encoded_tid = quote(self._thread_id, safe="")
        encoded_iid = quote(instance_id, safe="")
        resp = await self._client.delete(
            urljoin(self._base_url, f"threads/{encoded_tid}/surfaces/{encoded_iid}"),
            headers=self._headers,
        )
        if resp.status_code != 200:
            raise ValueError(f"Dismiss failed (HTTP {resp.status_code}): {resp.text}")
        data = resp.json()
        return data.get("commit") if isinstance(data, dict) else None

    async def trigger_surface_action(
        self,
        instance_id: str,
        surface_id: str,
        action_id: str,
        *,
        label: str = "",
        payload: dict[str, Any] | None = None,
        data_model: dict[str, Any] | None = None,
        source_component_id: str = "root",
        timestamp: str | None = None,
        user_message: str | None = None,
    ) -> dict[str, Any]:
        from datetime import datetime, timezone

        encoded_tid = quote(self._thread_id, safe="")
        action_obj: dict[str, Any] = {
            "name": action_id,
            "surfaceId": surface_id,
            "sourceComponentId": source_component_id,
            "timestamp": timestamp or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "context": dict(payload or {}),
        }
        if user_message:
            action_obj["userMessage"] = user_message
        req_payload: dict[str, Any] = {
            "instanceId": instance_id,
            "surfaceId": surface_id,
            "action": action_obj,
            "actionId": action_id,
            "label": label or user_message or action_id,
            "payload": payload or {},
            "startRun": False,
        }
        if data_model is not None:
            req_payload["dataModel"] = data_model
        body = TypeAdapter(dict[str, Any]).dump_json(req_payload).decode("utf-8")
        headers = {"Content-Type": "application/json", **self._headers}
        resp = await self._client.post(
            urljoin(self._base_url, f"threads/{encoded_tid}/surface-action"),
            content=body,
            headers=headers,
        )
        if resp.status_code != 200:
            raise ValueError(f"Surface action failed (HTTP {resp.status_code}): {resp.text}")
        return resp.json()

    async def resume_latest(
        self, *, all_workspaces: bool = False
    ) -> tuple[SessionSummary, MessagesSnapshotEvent] | None:
        sessions = await self.list_sessions(all_workspaces=all_workspaces, limit=1)
        if not sessions:
            return None
        return await self.resume_session(sessions[0].session_id)

    async def enqueue_prompt(
        self,
        text: str = "",
        *,
        kind: str = "steer",
        content: Sequence[InputContent] | None = None,
    ) -> Any:
        encoded = quote(self._thread_id, safe="")
        payload: dict[str, Any] = {
            "text": text,
            "kind": "steer" if kind == "steer" else "followUp",
        }
        if content:
            payload["content"] = [
                p.model_dump(mode="json", by_alias=True, exclude_none=True) for p in content
            ]
        body = TypeAdapter(dict[str, Any]).dump_json(payload).decode("utf-8")
        headers = {"Content-Type": "application/json", **self._headers}
        inject_trace_headers(headers)
        resp = await self._client.post(
            urljoin(self._base_url, f"threads/{encoded}/queue"),
            content=body,
            headers=headers,
        )
        if resp.status_code not in (200, 201):
            raise ValueError(f"Remote queue failed (HTTP {resp.status_code}): {resp.text}")
        return resp.json().get("entry")

    async def list_turns(self) -> list[Any]:
        from ara.core.sessions import TurnNode

        encoded = quote(self._thread_id, safe="")
        resp = await self._client.get(
            urljoin(self._base_url, f"threads/{encoded}/turns"),
            headers=self._headers,
        )
        resp.raise_for_status()
        data = resp.json()
        raw_turns = data.get("turns") if isinstance(data, dict) else []
        return [TurnNode.model_validate(t) for t in raw_turns or ()]

    async def compact(self, *, focus: str | None = None) -> tuple[Any, MessagesSnapshotEvent]:
        from ara.core.session import CompactResult

        encoded = quote(self._thread_id, safe="")
        payload = {"focus": focus} if focus else {}
        body = TypeAdapter(dict[str, Any]).dump_json(payload).decode("utf-8")
        headers = {"Content-Type": "application/json", **self._headers}
        inject_trace_headers(headers)
        resp = await self._client.post(
            urljoin(self._base_url, f"threads/{encoded}/compact"),
            content=body,
            headers=headers,
        )
        if resp.status_code != 200:
            raise ValueError(f"Remote compact failed (HTTP {resp.status_code}): {resp.text}")
        data = resp.json()
        res = CompactResult.model_validate(data["result"])
        snap = MessagesSnapshotEvent.model_validate(data["snapshot"])
        self._messages[:] = list(snap.messages)
        return res, snap

    async def export_transcript(self, *, fmt: str = "html") -> tuple[str, str, str]:
        encoded = quote(self._thread_id, safe="")
        chosen = "jsonl" if fmt == "jsonl" else "html"
        resp = await self._client.get(
            urljoin(self._base_url, f"threads/{encoded}/export?format={chosen}"),
            headers=self._headers,
        )
        if resp.status_code != 200:
            raise ValueError(f"Remote export failed (HTTP {resp.status_code}): {resp.text}")
        ext = "jsonl" if chosen == "jsonl" else "html"
        return (
            resp.text,
            resp.headers.get("content-type", "text/html; charset=utf-8"),
            f"ara-{self._thread_id[:12]}.{ext}",
        )

    def reset(self) -> None:
        self._messages.clear()
        self._thread_id = str(uuid4())

    def cancel(self) -> None:
        if self._active_task is None or self._active_task.done():
            return
        reader = self._active_task
        started, thread_id, run_id = self._active_request

        async def _cancel_remote() -> None:
            ready = asyncio.create_task(started.wait())
            try:
                await asyncio.wait({ready, reader}, return_when=asyncio.FIRST_COMPLETED)
                if reader.done():
                    return
                encoded = quote(thread_id, safe="")
                resp = await self._client.post(
                    urljoin(self._base_url, f"threads/{encoded}/cancel"),
                    params={"runId": run_id},
                    headers=self._headers,
                )
                if resp.status_code in (404, 405):
                    # External AG-UI servers may only support disconnect cancellation.
                    reader.cancel()
                else:
                    resp.raise_for_status()
            finally:
                ready.cancel()
                await asyncio.gather(ready, return_exceptions=True)

        task = asyncio.create_task(_cancel_remote(), name="ara-tui-cancel-remote")
        self._aux_tasks.add(task)
        task.add_done_callback(self._aux_tasks.discard)
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())

    async def submit_ask_user_answer(
        self,
        request_id: str,
        answers: dict[str, list[str]],
        custom_answers: dict[str, str] | None = None,
        *,
        cancelled: bool = False,
    ) -> tuple[bool, int, str]:
        """POST an interactive `AskUser` / MCP elicitation answer to `ara serve`.

        Returns `(ok, status_code, detail)` so callers can distinguish stale `404`
        requests from retryable transient errors.
        """
        encoded_id = quote(request_id, safe="")
        payload = {
            "answers": answers,
            "custom_answers": custom_answers or {},
            "cancelled": cancelled,
        }
        body = TypeAdapter(dict[str, Any]).dump_json(payload).decode("utf-8")
        headers = {"Content-Type": "application/json", **self._headers}
        inject_trace_headers(headers)
        resp = await asyncio.wait_for(
            self._client.post(
                urljoin(self._base_url, f"ask-user/{encoded_id}"),
                content=body,
                headers=headers,
            ),
            timeout=15.0,
        )
        if resp.status_code == 200:
            return True, 200, ""
        return False, resp.status_code, resp.text.strip()[:240]

    def answer_ask_user(
        self,
        request_id: str,
        answers: dict[str, list[str]],
        custom_answers: dict[str, str] | None = None,
        *,
        cancelled: bool = False,
    ) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(
            self.submit_ask_user_answer(
                request_id, answers, custom_answers, cancelled=cancelled
            ),
            name=f"ara-tui-ask-user-{request_id[:8]}",
        )
        self._aux_tasks.add(task)

        def _on_done(t: asyncio.Task[tuple[bool, int, str]]) -> None:
            self._aux_tasks.discard(t)
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                logger.warning("Failed to POST AskUser answer: %s", type(exc).__name__)
                return
            ok, status, _detail = t.result()
            if not ok:
                logger.warning("Remote AskUser answer rejected (HTTP %d)", status)

        task.add_done_callback(_on_done)

    async def stream_background_events(self) -> AsyncIterator[BaseEvent]:
        """Consume idle background AG-UI push events (MCP completions, notices, wakeups) from `GET /events`."""
        query = urlencode({"thread_id": self._thread_id})
        url = urljoin(self._base_url, f"events?{query}")
        headers = {"Accept": "text/event-stream", **self._headers}
        async with self._client.stream("GET", url, headers=headers) as response:
            if response.status_code in (401, 403):
                raise PermissionError(f"Background events unauthorized (HTTP {response.status_code})")
            if response.status_code in (404, 405, 501):
                return
            if response.status_code != 200:
                raise RuntimeError(f"Background events stream failed (HTTP {response.status_code})")
            data_lines: list[str] = []
            async for raw_line in response.aiter_lines():
                line = raw_line.rstrip("\r")
                if not line:
                    if data_lines:
                        payload = "\n".join(data_lines).strip()
                        data_lines.clear()
                        if payload and payload != "[DONE]":
                            yield _AGUI_EVENT_ADAPTER.validate_json(payload)
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("data:"):
                    data_lines.append(line[5:].lstrip(" "))
            if data_lines:
                payload = "\n".join(data_lines).strip()
                if payload and payload != "[DONE]":
                    yield _AGUI_EVENT_ADAPTER.validate_json(payload)

    async def reload_plugins(self) -> ReloadResult:
        resp = await self._client.post(urljoin(self._base_url, "reload"), headers=self._headers)
        if resp.status_code != 200:
            raise RuntimeError(f"Remote reload failed (HTTP {resp.status_code})")
        data = resp.json()
        self._remote_commands = [
            CommandSpec.model_validate(c)
            for c in (data.get("commands") or [])
            if isinstance(c, dict)
        ]
        self._remote_chips = [
            StatusChip.model_validate(c)
            for c in (data.get("statusChips") or [])
            if isinstance(c, dict)
        ]
        await self.sync_metadata()
        return ReloadResult.model_validate(data)

    async def start(self) -> None:
        return None

    async def execute_command(self, raw: str) -> AsyncIterator[BaseEvent]:
        url = urljoin(self._base_url, "commands")
        body = TypeAdapter(dict[str, Any]).dump_json(
            {"command": raw, "threadId": self._thread_id}
        ).decode("utf-8")
        async for ev in self._stream_sse(url, body=body, run_id=str(uuid4()), track_as_run=False):
            yield ev

    async def dispatch_action(
        self,
        surface_id: str,
        action_name: str,
        *,
        source_component_id: str = "root",
        timestamp: str | None = None,
        context: dict[str, Any] | None = None,
        user_message: str | None = None,
    ) -> AsyncIterator[BaseEvent]:
        from datetime import datetime, timezone

        url = urljoin(self._base_url, "a2ui/action")
        action_obj: dict[str, Any] = {
            "name": action_name,
            "surfaceId": surface_id,
            "sourceComponentId": source_component_id,
            "timestamp": timestamp or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "context": dict(context or {}),
        }
        if user_message:
            action_obj["userMessage"] = user_message
        body = TypeAdapter(dict[str, Any]).dump_json(
            {
                "version": "1.0",
                "action": action_obj,
                "threadId": self._thread_id,
            }
        ).decode("utf-8")
        async for ev in self._stream_sse(url, body=body, run_id=str(uuid4()), track_as_run=False):
            yield ev

    async def stream_run(
        self,
        prompt: UserMessageContent | None = None,
        *,
        resume: list[InterruptDecision] | None = None,
        forwarded_props: dict[str, Any] | None = None,
    ) -> AsyncIterator[BaseEvent]:
        run_id = str(uuid4())
        history_start = len(self._messages)
        if prompt is not None:
            self._messages.append(
                UserMessage(id=f"user-{uuid4().hex[:10]}", role="user", content=prompt)
            )
        run_input = RunAgentInput(
            thread_id=self._thread_id,
            run_id=run_id,
            protocol_version="1.0",
            state={},
            messages=list(self._messages),
            tools=[],
            context=[],
            forwarded_props=dict(forwarded_props or {}),
            resume=build_resume_entries(resume) if resume else None,
        )
        body = run_input.model_dump_json(by_alias=True, exclude_none=True)
        completed = False
        try:
            async for ev in self._stream_sse(self._url, body=body, run_id=run_id, track_as_run=True):
                if isinstance(ev, RunFinishedEvent):
                    completed = not isinstance(ev.outcome, RunFinishedCancelledOutcome)
                yield ev
        finally:
            if not completed:
                del self._messages[history_start:]

    async def _stream_sse(
        self,
        url: str,
        *,
        body: str,
        run_id: str,
        track_as_run: bool = True,
    ) -> AsyncIterator[BaseEvent]:
        queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()
        recorder = _RemoteHistoryRecorder(self._messages)
        started = asyncio.Event()
        path_label = urlsplit(url).path or "/ag-ui"

        async def _reader() -> None:
            saw_run_started = False
            errored = False
            cancelled = False
            with start_active_span(
                f"HTTP POST {path_label}",
                tracer_name="ara.tui.transport",
                kind="client",
                openinference_kind="CHAIN",
                attributes={
                    "http.request.method": "POST",
                    "url.path": path_label,
                    "ara.thread_id": self._thread_id,
                    "ara.run_id": run_id,
                },
            ) as span:
                headers = {
                    "Accept": "text/event-stream",
                    "Content-Type": "application/json",
                    **self._headers,
                }
                inject_trace_headers(headers)
                try:
                    async with self._client.stream("POST", url, content=body, headers=headers) as response:
                        if span is not None:
                            span.set_attribute("http.response.status_code", response.status_code)
                        if response.status_code >= 400:
                            errored = True
                            raw_err = await response.aread()
                            detail = raw_err.decode("utf-8", errors="replace").strip()
                            err_msg = f"HTTP {response.status_code}: {detail or 'request failed'}"
                            record_span_error(span, err_msg)
                            await queue.put(RunErrorEvent(message=err_msg))
                            return

                        data_lines: list[str] = []
                        async for raw_line in response.aiter_lines():
                            line = raw_line.rstrip("\r")
                            if not line:
                                if data_lines:
                                    payload = "\n".join(data_lines).strip()
                                    data_lines.clear()
                                    if payload and payload != "[DONE]":
                                        ev = _AGUI_EVENT_ADAPTER.validate_json(payload)
                                        if isinstance(ev, RunStartedEvent):
                                            saw_run_started = True
                                            started.set()
                                        elif isinstance(ev, RunErrorEvent):
                                            errored = True
                                            record_span_error(span, ev.message)
                                        elif isinstance(ev, RunFinishedEvent) and isinstance(
                                            ev.outcome, RunFinishedCancelledOutcome
                                        ):
                                            cancelled = True
                                            record_span_cancelled(span)
                                        recorder.observe(ev)
                                        await queue.put(ev)
                                continue
                            if line.startswith(":"):
                                continue
                            if line.startswith("data:"):
                                data_lines.append(line[5:].lstrip(" "))

                        if data_lines:
                            payload = "\n".join(data_lines).strip()
                            if payload and payload != "[DONE]":
                                ev = _AGUI_EVENT_ADAPTER.validate_json(payload)
                                if isinstance(ev, RunErrorEvent):
                                    errored = True
                                    record_span_error(span, ev.message)
                                elif isinstance(ev, RunFinishedEvent) and isinstance(
                                    ev.outcome, RunFinishedCancelledOutcome
                                ):
                                    cancelled = True
                                    record_span_cancelled(span)
                                recorder.observe(ev)
                                await queue.put(ev)
                        if not errored and not cancelled:
                            record_span_ok(span)
                except asyncio.CancelledError:
                    record_span_cancelled(span)
                    if saw_run_started:
                        await queue.put(
                            RunFinishedEvent(
                                thread_id=self._thread_id,
                                run_id=run_id,
                                outcome=RunFinishedCancelledOutcome(),
                            )
                        )
                except Exception as exc:
                    record_span_error(span, str(exc), error_type=type(exc).__name__)
                    await queue.put(RunErrorEvent(message=str(exc)))
                finally:
                    await queue.put(None)

        reader_task = asyncio.create_task(_reader(), name=f"ara-tui-sse-{run_id[:8]}")
        if track_as_run:
            self._active_task = reader_task
            self._active_request = (started, self._thread_id, run_id)
        try:
            while True:
                ev = await queue.get()
                if ev is None:
                    break
                yield ev
        finally:
            if not reader_task.done():
                reader_task.cancel()
            try:
                await reader_task
            except asyncio.CancelledError:
                pass
            if track_as_run and self._active_task is reader_task:
                self._active_task = None

    async def aclose(self) -> None:
        pending: list[asyncio.Task[Any]] = []
        if self._active_task is not None and not self._active_task.done():
            self._active_task.cancel()
            pending.append(self._active_task)
        for task in list(self._aux_tasks):
            if not task.done():
                task.cancel()
            pending.append(task)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._active_task = None
        self._aux_tasks.clear()
        if self._owns_client:
            await self._client.aclose()
