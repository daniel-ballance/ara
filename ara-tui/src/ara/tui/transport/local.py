"""In-process AG-UI 1.0 transport wrapping `ara.core.AraRuntime`."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from ag_ui.core import BaseEvent, InputContent, MessagesSnapshotEvent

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
)
from ara.core.attachments import UserMessageContent
from ara.settings import get_settings
from ara.tui.transport.canvas_events import is_canvas_event, subscribe_local_canvas
from ara.tui.transport.protocol import CanvasClientKind, CanvasDefaults, UnsubscribeFn

if TYPE_CHECKING:
    from pydantic_ai import Agent
    from pydantic_ai.models import Model
    from pydantic_ai_harness.permissions import PermissionMode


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
                thread_id=thread_id,
                project_mode=project_mode,
                state_dir=state_dir,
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
        return self.runtime.is_read_only_agent

    @property
    def canvas_defaults(self) -> CanvasDefaults:
        web = get_settings().web
        return CanvasDefaults(web.layout, web.default_canvas, web.follow_agent)

    @property
    def is_remote(self) -> bool:
        return False

    def set_permission_mode(self, mode: PermissionMode) -> None:
        self.runtime.set_permission_mode(mode)

    async def switch_permission_mode(self, mode: PermissionMode) -> PermissionMode:
        self.runtime.set_permission_mode(mode)
        return self.runtime.permission_mode

    def set_reasoning_effort(self, effort: str | bool | None) -> str | None:
        return self.runtime.set_reasoning_effort(effort)

    async def switch_reasoning_effort(self, effort: str | None) -> str | None:
        return self.runtime.set_reasoning_effort(effort)

    def set_model(self, model_ref: str) -> str:
        return self.runtime.set_model(model_ref)

    async def switch_model(self, model_ref: str) -> str:
        return self.runtime.set_model(model_ref)

    async def sync_metadata(self) -> None:
        return None

    async def register_ui_capabilities(self, capabilities: dict[str, Any]) -> None:
        from ara.core.a2ui.client_catalog import ClientUICapabilities

        self.runtime.ui_capabilities.register(ClientUICapabilities.model_validate(capabilities))

    def apply_runtime_settings(self, settings: Any) -> None:
        return None

    def subscribe_events(
        self,
        on_event: Callable[[BaseEvent], Any],
        on_wakeup: Callable[[str], Any],
    ) -> UnsubscribeFn:
        def background(event: BaseEvent) -> None:
            if not is_canvas_event(event):
                on_event(event)

        unsubscribe_canvas = subscribe_local_canvas(self.runtime, on_event)
        self.runtime.add_event_listener(background)
        self.runtime.add_wakeup_listener(on_wakeup)

        async def _unsubscribe() -> None:
            self.runtime.remove_event_listener(background)
            self.runtime.remove_wakeup_listener(on_wakeup)
            await unsubscribe_canvas()

        return _unsubscribe

    async def enqueue_prompt(
        self,
        text: str = "",
        *,
        kind: str = "steer",
        content: Sequence[InputContent] | None = None,
    ) -> Any:
        k: Literal["steer", "followUp"] = "steer" if kind == "steer" else "followUp"
        return self.runtime.enqueue_prompt(
            self.runtime.thread_id, text, kind=k, content=content
        )

    def pop_next_queued(self) -> UserMessageContent | None:
        entry = self.runtime.pop_next_queued_prompt(self.runtime.thread_id)
        if entry is None:
            return None
        return entry.content if entry.content else entry.text

    async def list_turns(self) -> list[Any]:
        return self.runtime.list_turns(self.runtime.thread_id)

    async def compact(self, *, focus: str | None = None) -> tuple[Any, MessagesSnapshotEvent]:
        return await self.runtime.compact_thread(self.runtime.thread_id, focus=focus)

    async def export_transcript(self, *, fmt: str = "html") -> tuple[str, str, str]:
        chosen: Literal["html", "jsonl"] = "jsonl" if fmt == "jsonl" else "html"
        return self.runtime.export_thread(self.runtime.thread_id, fmt=chosen)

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

    async def submit_ask_user_answer(
        self,
        request_id: str,
        answers: dict[str, list[str]],
        custom_answers: dict[str, str] | None = None,
        *,
        cancelled: bool = False,
    ) -> tuple[bool, int, str]:
        self.answer_ask_user(request_id, answers, custom_answers, cancelled=cancelled)
        return True, 200, ""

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

    async def arrange_canvas(
        self, order: list[str], *, page_id: str | None = None, expected_layout_rev: int | None = None,
    ) -> dict[str, Any] | None:
        commit = await self.runtime.user_arrange_canvas(
            self.thread_id, order=order, page_id=page_id, expected_layout_rev=expected_layout_rev,
        )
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
        confirmed: bool = False,
        confirmation_token: str | None = None,
        plan_digest: str | None = None,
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
            confirmed=confirmed,
            confirmation_token=confirmation_token,
            plan_digest=plan_digest,
        )

    async def patch_surface_data(
        self, instance_id: str, *, patch: dict[str, Any], deletes: Sequence[str] = (),
        client_mutation_id: str | None = None,
    ) -> dict[str, Any]:
        commit, record = await self.runtime.user_patch_surface_data(
            self.thread_id, instance_id, patch=patch, deletes=deletes,
        )
        return {
            "ok": True, "instanceId": record.instance_id, "contentRev": record.content_rev,
            "clientMutationId": client_mutation_id, "commit": commit.to_wire_value(),
        }

    async def report_canvas_presence(
        self, *, active_page_id: str | None, focused_instance_id: str | None,
        client_id: str, client_kind: CanvasClientKind = "tui", leaving: bool = False,
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        snapshot = self.runtime.update_canvas_presence(
            thread_id or self.thread_id, active_page_id=active_page_id,
            focused_instance_id=focused_instance_id, client_id=client_id,
            client_kind=client_kind, leaving=leaving,
        )
        return {"ok": True, **snapshot}

    async def apply_canvas_template(
        self, name: str, *, only_if_pristine: bool = False,
    ) -> dict[str, Any] | None:
        commit, _, _ = await self.runtime.apply_canvas_template(
            self.thread_id, name=name, only_if_pristine=only_if_pristine, reveal_hint="user",
        )
        return commit.to_wire_value() if commit is not None else None

    async def aclose(self) -> None:
        await self.runtime.aclose()
