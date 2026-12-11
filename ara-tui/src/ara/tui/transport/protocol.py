"""Unified async AG-UI 1.0 client transport protocol for `ara-tui`."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

from ag_ui.core import BaseEvent, InputContent, MessagesSnapshotEvent

from ara.core import (
    CommandSpec,
    InterruptDecision,
    ModelChoice,
    PluginSummary,
    ReloadResult,
    SessionSummary,
    StatusChip,
)
from ara.core.attachments import UserMessageContent

if TYPE_CHECKING:
    from pydantic_ai_harness.permissions import PermissionMode

UnsubscribeFn = Callable[[], Awaitable[None]]


CanvasLayoutMode = Literal["auto", "chat-first", "canvas-first"]
CanvasClientKind = Literal["web", "app", "tui", "other"]


@dataclass(frozen=True, slots=True)
class CanvasDefaults:
    web_layout: Literal["chat-first", "canvas-first"] = "chat-first"
    default_canvas: str | None = None
    follow_agent: bool = True

    @classmethod
    def from_health(cls, data: dict[str, Any]) -> CanvasDefaults:
        template, follow = data.get("defaultCanvas"), data.get("followAgent")
        return cls(
            web_layout="canvas-first" if data.get("webLayout") == "canvas-first" else "chat-first",
            default_canvas=template if isinstance(template, str) else None,
            follow_agent=follow if isinstance(follow, bool) else True,
        )


class AGUITransport(Protocol):
    """Unified async protocol consumed by `ara-tui` for both in-process and HTTP `ara-core` runtimes."""

    @property
    def canvas_defaults(self) -> CanvasDefaults: ...

    @property
    def thread_id(self) -> str: ...

    @property
    def agent_name(self) -> str | None: ...

    @property
    def model_label(self) -> str: ...

    @property
    def model_display_name(self) -> str | None: ...

    @property
    def reasoning_effort(self) -> str | None: ...

    @property
    def context_window(self) -> int | None: ...

    @property
    def permission_mode(self) -> PermissionMode: ...

    @property
    def is_read_only_agent(self) -> bool: ...

    @property
    def is_remote(self) -> bool: ...

    def stream_run(
        self,
        prompt: UserMessageContent | None = None,
        *,
        resume: list[InterruptDecision] | None = None,
        forwarded_props: dict[str, Any] | None = None,
    ) -> AsyncIterator[BaseEvent]: ...

    def cancel(self) -> None: ...

    def reset(self) -> None: ...

    async def start(self) -> None: ...

    async def aclose(self) -> None: ...

    async def sync_metadata(self) -> None: ...

    async def register_ui_capabilities(self, capabilities: dict[str, Any]) -> None: ...

    def apply_runtime_settings(self, settings: Any) -> None: ...

    def subscribe_events(
        self,
        on_event: Callable[[BaseEvent], Any],
        on_wakeup: Callable[[str], Any],
    ) -> UnsubscribeFn: ...

    def answer_ask_user(
        self,
        request_id: str,
        answers: dict[str, list[str]],
        custom_answers: dict[str, str] | None = None,
        *,
        cancelled: bool = False,
    ) -> None: ...

    async def submit_ask_user_answer(
        self,
        request_id: str,
        answers: dict[str, list[str]],
        custom_answers: dict[str, str] | None = None,
        *,
        cancelled: bool = False,
    ) -> tuple[bool, int, str]: ...

    def set_model(self, model_ref: str) -> str: ...

    async def switch_model(self, model_ref: str) -> str: ...

    async def switch_permission_mode(self, mode: PermissionMode) -> PermissionMode: ...

    async def switch_reasoning_effort(self, effort: str | None) -> str | None: ...

    async def discover_models(self) -> list[ModelChoice]: ...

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

    async def reload_plugins(self) -> ReloadResult: ...

    async def get_surfaces(self) -> dict[str, Any] | None: ...

    async def promote_surface(self, instance_id: str) -> dict[str, Any] | None: ...

    async def arrange_canvas(
        self, order: list[str], *, page_id: str | None = None, expected_layout_rev: int | None = None,
    ) -> dict[str, Any] | None: ...

    async def dismiss_surface(self, instance_id: str) -> dict[str, Any] | None: ...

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
    ) -> dict[str, Any] | None: ...

    async def patch_surface_data(
        self, instance_id: str, *, patch: dict[str, Any], deletes: Sequence[str] = (),
        client_mutation_id: str | None = None,
    ) -> dict[str, Any]: ...

    async def report_canvas_presence(
        self, *, active_page_id: str | None, focused_instance_id: str | None,
        client_id: str, client_kind: CanvasClientKind = "tui", leaving: bool = False,
        thread_id: str | None = None,
    ) -> dict[str, Any]: ...

    async def apply_canvas_template(
        self, name: str, *, only_if_pristine: bool = False,
    ) -> dict[str, Any] | None: ...

    async def list_sessions(
        self,
        *,
        all_workspaces: bool = False,
        query: str | None = None,
        limit: int = 50,
    ) -> list[SessionSummary]: ...

    async def fork_session(
        self, *, title: str | None = None, turn_index: int | None = None
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]: ...

    async def delete_session(self, session_id: str) -> bool: ...

    async def resume_session(
        self, session_id: str
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]: ...

    async def resume_latest(
        self, *, all_workspaces: bool = False
    ) -> tuple[SessionSummary, MessagesSnapshotEvent] | None: ...

    async def list_turns(self) -> list[Any]: ...

    async def compact(self, *, focus: str | None = None) -> tuple[Any, MessagesSnapshotEvent]: ...

    async def export_transcript(self, *, fmt: str = "html") -> tuple[str, str, str]: ...

    async def enqueue_prompt(
        self,
        text: str = "",
        *,
        kind: str = "steer",
        content: Sequence[InputContent] | None = None,
    ) -> Any: ...

    def pop_next_queued(self) -> UserMessageContent | None: ...
