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
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from ag_ui.core import (
    ActivityDeltaEvent,
    ActivitySnapshotEvent,
    BaseEvent,
    CustomEvent,
    ResumeEntry,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    UserMessage,
)
from pydantic import BaseModel, Field
from pydantic_ai import Agent, CancellationToken, DeferredToolRequests
from pydantic_ai.exceptions import RunCancelled
from pydantic_ai.messages import CapabilityEvent, ModelMessage
from pydantic_ai.models import Model, infer_model, infer_model_profile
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
    is_ara_model,
    lookup_context_window,
    parse_provider_model,
    resolve_model,
)
from ara.core.a2ui import (
    STATUS_ACTIVITY_TYPE,
    STATUS_MESSAGE_ID,
    A2UICapability,
    StatusChip,
)
from ara.core.plugins import CommandSpec, PluginRegistry, PluginSummary, ReloadResult

ASK_USER_EVENT_NAME = "ara.ask_user"
NOTICE_EVENT_NAME = "ara.notice"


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

        self.plugins = (
            plugins
            if plugins is not None
            else PluginRegistry.for_workspace(self.workspace_dir)
        )
        self.plugins.reload()

        self._model_override: Model | None = None
        self._model_label: str = "default"
        self._context_window: int | None = None
        self._init_model(model)

        self._active_token: CancellationToken | None = None
        self._active_queue: asyncio.Queue[BaseEvent | None] | None = None
        self._pending_ask_futures: dict[str, asyncio.Future[AskUserResponse]] = {}
        self._permissions_cap = Permissions(mode=permission_mode) if enable_permissions else None
        self._a2ui_cap = A2UICapability() if enable_a2ui else None

    @property
    def thread_id(self) -> str:
        return self._thread_id

    @property
    def model_label(self) -> str:
        return self._model_label

    @property
    def context_window(self) -> int | None:
        return self._context_window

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
        return self.plugins.reload()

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

    def cancel(self) -> None:
        if self._active_token is not None:
            self._active_token.cancel()
        for req_id, fut in list(self._pending_ask_futures.items()):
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
    ) -> None:
        fut = self._pending_ask_futures.pop(request_id, None)
        if fut is None or fut.done():
            return
        if cancelled:
            fut.set_result(AskUserResponse(cancelled=True))
            return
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

    async def _answer_ask_user(self, request: AskUserRequest) -> AskUserResponse:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[AskUserResponse] = loop.create_future()
        self._pending_ask_futures[request.id] = fut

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
        if self._active_queue is not None:
            await self._active_queue.put(
                CustomEvent(
                    name=ASK_USER_EVENT_NAME,
                    value=prompt.model_dump(mode="json"),
                )
            )
        try:
            return await fut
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

    def runtime_capabilities(self) -> list[Any]:
        capabilities: list[Any] = []
        if self._permissions_cap is not None:
            capabilities.append(self._permissions_cap)
        if self._enable_ask_user:
            capabilities.append(AskUser(answerer=self._answer_ask_user))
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
        """Run one turn through `AraAGUIAdapter` and yield AG-UI 1.0 `BaseEvent`s."""
        run_id = run_input.run_id if run_input is not None else str(uuid4())
        thread_id = run_input.thread_id if run_input is not None else self._thread_id
        token = CancellationToken()
        self._active_token = token

        queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()
        self._active_queue = queue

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
        capabilities = self.runtime_capabilities()
        workspace = LocalWorkspaceBackend(self.workspace_dir) if self._enable_workspace else None

        def _on_complete(result: Any) -> None:
            if run_input is None:
                self.message_history = list(result.all_messages())

        def _on_cancel(cancelled: RunCancelled) -> None:
            if run_input is None:
                self.message_history = list(cancelled.all_messages())

        async def _producer() -> None:
            try:
                async for agui_event in adapter.run_stream(
                    output_type=[str, DeferredToolRequests],
                    message_history=history_arg,
                    conversation_id=thread_id,
                    model=self._model_override,
                    cancellation_token=token,
                    capabilities=capabilities or None,
                    workspace=workspace,
                    on_complete=_on_complete,
                    on_cancel=_on_cancel,
                ):
                    await queue.put(agui_event)
                if self.status_chips():
                    await queue.put(self.status_snapshot_event())
            except asyncio.CancelledError:
                await queue.put(
                    RunFinishedEvent(
                        thread_id=thread_id,
                        run_id=run_id,
                        outcome=RunFinishedCancelledOutcome(),
                    )
                )
            except Exception as exc:
                await queue.put(RunErrorEvent(message=str(exc)))
            finally:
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
            self._active_token = None
            self._active_queue = None

    async def aclose(self) -> None:
        self.cancel()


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
