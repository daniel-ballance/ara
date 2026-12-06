"""Shared fixtures, `FakeAGUITransport`, `wait_for_ui`, and `serve_asgi` helpers for `ara-tui` tests."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from ag_ui.core import BaseEvent, CustomEvent, InputContent, MessagesSnapshotEvent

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
from ara.core.protocol import ASK_USER_EVENT_NAME
from ara.tui.transport import UnsubscribeFn

if TYPE_CHECKING:
    from pydantic_ai_harness.permissions import PermissionMode


async def wait_for_ui(
    pilot: Any,
    predicate: Callable[[], object],
    *,
    timeout: float = 3.0,
    step: float = 0.01,
) -> None:
    """Poll Textual `pilot.pause(step)` until `predicate()` becomes truthy or `timeout` elapses."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            break
        await pilot.pause(step)
    # Flush one layout/message pass so newly mounted children are clickable.
    await pilot.pause()


@asynccontextmanager
async def serve_asgi(app: Any, *, startup_timeout: float = 5.0) -> AsyncIterator[str]:
    """Serve `app` with a real `uvicorn.Server` on an ephemeral 127.0.0.1 port; yield its base URL.

    Used by remote-parity tests that need genuine TCP streaming (SSE, cancellation) rather than
    `httpx2.ASGITransport`, which buffers responses.
    """
    import uvicorn

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical", lifespan="on")
        )
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        serve_task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(startup_timeout):
                while not server.started:
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            await asyncio.wait_for(serve_task, timeout=3.0)


class FakeAGUITransport:
    """Scripted AG-UI 1.0 transport implementing the full unified `AGUITransport` protocol."""

    def __init__(self, turns: list[list[BaseEvent]]) -> None:
        self._turns = list(turns)
        self._answered = asyncio.Event()
        self.received_prompts: list[UserMessageContent | None] = []
        self.received_resumes: list[list[InterruptDecision] | None] = []
        self.received_forwarded_props: list[dict[str, Any] | None] = []
        self.ask_user_answers: list[tuple[str, dict[str, list[str]], dict[str, str] | None, bool]] = []
        self.reset_called = False
        self._model = "test:demo-model"
        self._reasoning_effort: str | None = None
        self._permission_mode: PermissionMode = "auto"

    @property
    def thread_id(self) -> str:
        return "thread-test"

    @property
    def agent_name(self) -> str | None:
        return None

    @property
    def model_label(self) -> str:
        return self._model

    @property
    def model_display_name(self) -> str | None:
        return None

    @property
    def reasoning_effort(self) -> str | None:
        return self._reasoning_effort

    @property
    def context_window(self) -> int | None:
        return 100_000

    @property
    def permission_mode(self) -> PermissionMode:
        return self._permission_mode

    @property
    def is_read_only_agent(self) -> bool:
        return False

    @property
    def is_remote(self) -> bool:
        return False

    async def stream_run(
        self,
        prompt: UserMessageContent | None = None,
        *,
        resume: list[InterruptDecision] | None = None,
        forwarded_props: dict[str, Any] | None = None,
    ) -> AsyncIterator[BaseEvent]:
        self.received_prompts.append(prompt)
        self.received_resumes.append(resume)
        self.received_forwarded_props.append(forwarded_props)
        events = self._turns.pop(0) if self._turns else []
        for ev in events:
            asking = isinstance(ev, CustomEvent) and ev.name == ASK_USER_EVENT_NAME
            if asking:
                self._answered.clear()
            yield ev
            if asking:
                await self._answered.wait()
            await asyncio.sleep(0)

    def cancel(self) -> None:
        return None

    def reset(self) -> None:
        self.reset_called = True

    async def start(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    async def sync_metadata(self) -> None:
        return None

    def apply_runtime_settings(self, settings: Any) -> None:
        return None

    def subscribe_events(
        self,
        on_event: Callable[[BaseEvent], Any],
        on_wakeup: Callable[[str], Any],
    ) -> UnsubscribeFn:
        async def _noop() -> None:
            return None

        return _noop

    def answer_ask_user(
        self,
        request_id: str,
        answers: dict[str, list[str]],
        custom_answers: dict[str, str] | None = None,
        *,
        cancelled: bool = False,
    ) -> None:
        self.ask_user_answers.append((request_id, answers, custom_answers, cancelled))
        self._answered.set()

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

    def set_model(self, model_ref: str) -> str:
        self._model = model_ref
        return model_ref

    async def switch_model(self, model_ref: str) -> str:
        return self.set_model(model_ref)

    async def switch_permission_mode(self, mode: PermissionMode) -> PermissionMode:
        self._permission_mode = mode
        return mode

    async def switch_reasoning_effort(self, effort: str | None) -> str | None:
        self._reasoning_effort = effort
        return effort

    async def discover_models(self) -> list[ModelChoice]:
        return []

    def list_commands(self) -> list[CommandSpec]:
        return []

    def describe_plugins(self) -> list[PluginSummary]:
        return []

    def status_chips(self) -> list[StatusChip]:
        return []

    async def execute_command(self, raw: str) -> AsyncIterator[BaseEvent]:
        if False:
            yield  # pragma: no cover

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
        if False:
            yield  # pragma: no cover

    async def reload_plugins(self) -> ReloadResult:
        raise NotImplementedError("reload_plugins is not supported on FakeAGUITransport")

    async def get_surfaces(self) -> dict[str, Any] | None:
        return None

    async def promote_surface(self, instance_id: str) -> dict[str, Any] | None:
        return None

    async def arrange_canvas(self, order: list[str]) -> dict[str, Any] | None:
        return None

    async def dismiss_surface(self, instance_id: str) -> dict[str, Any] | None:
        return None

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
    ) -> dict[str, Any] | None:
        return None

    async def list_sessions(
        self,
        *,
        all_workspaces: bool = False,
        query: str | None = None,
        limit: int = 50,
    ) -> list[SessionSummary]:
        return []

    async def fork_session(
        self, *, title: str | None = None, turn_index: int | None = None
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        raise NotImplementedError("fork_session is not supported on FakeAGUITransport")

    async def delete_session(self, session_id: str) -> bool:
        return False

    async def resume_session(
        self, session_id: str
    ) -> tuple[SessionSummary, MessagesSnapshotEvent]:
        raise NotImplementedError("resume_session is not supported on FakeAGUITransport")

    async def resume_latest(
        self, *, all_workspaces: bool = False
    ) -> tuple[SessionSummary, MessagesSnapshotEvent] | None:
        return None

    async def list_turns(self) -> list[Any]:
        raise NotImplementedError("list_turns is not supported on FakeAGUITransport")

    async def compact(self, *, focus: str | None = None) -> tuple[Any, MessagesSnapshotEvent]:
        raise NotImplementedError("compact is not supported on FakeAGUITransport")

    async def export_transcript(self, *, fmt: str = "html") -> tuple[str, str, str]:
        raise NotImplementedError("export_transcript is not supported on FakeAGUITransport")

    async def enqueue_prompt(
        self,
        text: str = "",
        *,
        kind: str = "steer",
        content: Sequence[InputContent] | None = None,
    ) -> Any:
        raise NotImplementedError("enqueue_prompt is not supported on FakeAGUITransport")

    def pop_next_queued(self) -> UserMessageContent | None:
        return None
