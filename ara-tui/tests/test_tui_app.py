"""Headless Textual Pilot UI tests for AraTuiApp."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from ag_ui.core import (
    ActivitySnapshotEvent,
    BaseEvent,
    CustomEvent,
    Interrupt,
    ReasoningEndEvent,
    ReasoningMessageContentEvent,
    ReasoningMessageEndEvent,
    ReasoningMessageStartEvent,
    ReasoningStartEvent,
    RunErrorEvent,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    RunFinishedSuccessOutcome,
    RunStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    TokenUsage,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from ara.tui.app import AraTuiApp
from ara.tui.models import InterruptDecision
from ara.tui.state import ASK_USER_EVENT_NAME
from ara.tui.widgets import (
    A2UISurfaceBlock,
    ApprovalCard,
    AskUserCard,
    AssistantMarkdownBlock,
    Composer,
    McpAppBlock,
    NoticeBlock,
    ReasoningBlock,
    ToolCallBlock,
)


class FakeAGUITransport:
    """Scripted AG-UI 1.0 transport for deterministic Textual Pilot tests."""

    def __init__(self, turns: list[list[BaseEvent]]) -> None:
        self._turns = list(turns)
        self._answered = asyncio.Event()
        self.received_prompts: list[str | None] = []
        self.received_resumes: list[list[InterruptDecision] | None] = []
        self.ask_user_answers: list[tuple[str, dict[str, list[str]], dict[str, str] | None, bool]] = []
        self.reset_called = False
        self._model = "test:demo-model"

    @property
    def thread_id(self) -> str:
        return "thread-test"

    @property
    def model_label(self) -> str:
        return self._model

    @property
    def context_window(self) -> int | None:
        return 100_000

    async def stream_run(
        self,
        prompt: str | None = None,
        *,
        resume: list[InterruptDecision] | None = None,
    ) -> AsyncIterator[BaseEvent]:
        self.received_prompts.append(prompt)
        self.received_resumes.append(resume)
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

    def set_model(self, model_ref: str) -> str:
        self._model = model_ref
        return model_ref

    def reset(self) -> None:
        self.reset_called = True

    async def aclose(self) -> None:
        return None


def test_tui_streams_reasoning_tools_markdown_a2ui_and_toggles(tmp_path: Path) -> None:
    transport = FakeAGUITransport(
        turns=[
            [
                RunStartedEvent(thread_id="t1", run_id="r1", timestamp=1000),
                ReasoningStartEvent(message_id="rs1", timestamp=1000),
                ReasoningMessageStartEvent(message_id="rs1", role="reasoning", timestamp=1000),
                ReasoningMessageContentEvent(message_id="rs1", delta="Thinking hard", timestamp=1200),
                ReasoningMessageEndEvent(message_id="rs1", timestamp=2000),
                ReasoningEndEvent(message_id="rs1", timestamp=2000),
                ToolCallStartEvent(tool_call_id="tc1", tool_call_name="run_code"),
                ToolCallArgsEvent(tool_call_id="tc1", delta='{"code": "await list_files()"}'),
                ToolCallEndEvent(tool_call_id="tc1"),
                ToolCallResultEvent(message_id="tr1", tool_call_id="tc1", content="README.md", role="tool"),
                ActivitySnapshotEvent(
                    message_id="mcp1",
                    activity_type="mcp-apps",
                    content={"resourceUri": "ui://demo/chart", "serverId": "demo"},
                ),
                ActivitySnapshotEvent(
                    message_id="a2ui1",
                    activity_type="a2ui-surface",
                    content={
                        "a2ui_operations": [
                            {
                                "version": "1.0",
                                "createSurface": {
                                    "surfaceId": "a2ui1",
                                    "catalogId": "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json",
                                    "components": [
                                        {"id": "txt", "component": "Text", "text": "**Build:** green"},
                                        {"id": "lbl", "component": "Text", "text": "Deploy"},
                                        {
                                            "id": "btn",
                                            "component": "Button",
                                            "child": "lbl",
                                            "action": {"event": {"name": "deploy", "userMessage": "Deploy"}},
                                        },
                                        {"id": "root", "component": "Column", "children": ["txt", "btn"]},
                                    ],
                                },
                            }
                        ]
                    },
                ),
                TextMessageStartEvent(message_id="m1", role="assistant"),
                TextMessageContentEvent(message_id="m1", delta="All checks **passed**."),
                TextMessageEndEvent(message_id="m1"),
                RunFinishedEvent(
                    thread_id="t1",
                    run_id="r1",
                    outcome=RunFinishedSuccessOutcome(),
                    usage=[TokenUsage(input_tokens=500, output_tokens=100, total_tokens=600)],
                ),
            ]
        ]
    )

    async def _run() -> None:
        app = AraTuiApp(transport, workspace_dir=tmp_path)
        async with app.run_test(size=(100, 32)) as pilot:
            composer = app.query_one(Composer)
            composer.editor.load_text("Run checks")
            await pilot.press("enter")
            await pilot.pause(0.1)

            assert transport.received_prompts == ["Run checks"]
            assert len(app.query(ReasoningBlock)) == 1
            assert len(app.query(ToolCallBlock)) == 1
            assert len(app.query(McpAppBlock)) == 1
            assert len(app.query(A2UISurfaceBlock)) == 1
            assert len(app.query(AssistantMarkdownBlock)) == 1
            assert app.state.last_assistant_text == "All checks **passed**."

            tool_widget = app.query_one(ToolCallBlock)
            reasoning_widget = app.query_one(ReasoningBlock)
            assert tool_widget._expanded is False
            assert reasoning_widget._expanded is False

            # Ctrl+O toggles tools only; Ctrl+T toggles thinking separately (matching Pi).
            await pilot.press("ctrl+o")
            await pilot.pause()
            assert tool_widget._expanded is True
            assert reasoning_widget._expanded is False

            await pilot.press("ctrl+t")
            await pilot.pause()
            assert reasoning_widget._expanded is True

            # Slash commands: /model and /clear
            await app.execute_slash_command("/model x:grok-4.7")
            assert transport.model_label == "x:grok-4.7"

            await app.execute_slash_command("/clear")
            await pilot.pause()
            assert transport.reset_called is True
            assert len(app.query(AssistantMarkdownBlock)) == 0
            assert len(app.query(NoticeBlock)) == 1

    asyncio.run(_run())


async def _wait_for_ui(pilot: Any, predicate: Any, *, timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            break
        await pilot.pause(0.05)


def test_tui_approval_interrupt_keyboard_flow(tmp_path: Path) -> None:
    transport = FakeAGUITransport(
        turns=[
            [
                RunStartedEvent(thread_id="t1", run_id="r1"),
                RunFinishedEvent(
                    thread_id="t1",
                    run_id="r1",
                    outcome=RunFinishedInterruptOutcome(
                        interrupts=[
                            Interrupt(
                                id="int-tc1",
                                reason="tool_call",
                                tool_call_id="tc1",
                                message="Approve shell({'command': 'git push'})?",
                            )
                        ]
                    ),
                ),
            ],
            [
                RunStartedEvent(thread_id="t1", run_id="r2"),
                TextMessageStartEvent(message_id="m2", role="assistant"),
                TextMessageContentEvent(message_id="m2", delta="Pushed cleanly."),
                TextMessageEndEvent(message_id="m2"),
                RunFinishedEvent(
                    thread_id="t1",
                    run_id="r2",
                    outcome=RunFinishedSuccessOutcome(),
                ),
            ],
        ]
    )

    async def _run() -> None:
        app = AraTuiApp(transport, workspace_dir=tmp_path)
        async with app.run_test(size=(100, 32)) as pilot:
            await app._submit_user_input("Push branch")
            await _wait_for_ui(pilot, lambda: len(app.query(ApprovalCard)) == 1)

            assert len(app.query(ApprovalCard)) == 1
            await pilot.press("y")
            await _wait_for_ui(
                pilot,
                lambda: len(app.query(ApprovalCard)) == 0
                and app.state.last_assistant_text == "Pushed cleanly.",
            )

            assert len(app.query(ApprovalCard)) == 0
            assert transport.received_resumes[1] is not None
            assert transport.received_resumes[1][0].approved is True
            assert app.state.last_assistant_text == "Pushed cleanly."

    asyncio.run(_run())


def test_tui_ask_user_card_submits_answer(tmp_path: Path) -> None:
    transport = FakeAGUITransport(
        turns=[
            [
                RunStartedEvent(thread_id="t1", run_id="r1"),
                CustomEvent(
                    name=ASK_USER_EVENT_NAME,
                    value={
                        "request_id": "req-1",
                        "questions": [
                            {
                                "header": "Env",
                                "question": "Select target",
                                "options": [{"label": "Staging"}, {"label": "Prod"}],
                            }
                        ],
                    },
                ),
                RunFinishedEvent(
                    thread_id="t1",
                    run_id="r1",
                    outcome=RunFinishedSuccessOutcome(),
                ),
            ]
        ]
    )

    async def _run() -> None:
        app = AraTuiApp(transport, workspace_dir=tmp_path)
        async with app.run_test(size=(100, 32)) as pilot:
            await app._submit_user_input("Deploy")
            await _wait_for_ui(pilot, lambda: len(app.query(AskUserCard)) == 1)

            assert len(app.query(AskUserCard)) == 1
            await pilot.click("#ask-submit-btn")
            await _wait_for_ui(
                pilot,
                lambda: len(app.query(AskUserCard)) == 0 and bool(transport.ask_user_answers),
            )

            assert len(app.query(AskUserCard)) == 0
            assert transport.ask_user_answers == [("req-1", {"Env": ["Staging"]}, {}, False)]

    asyncio.run(_run())


def test_tui_followup_queue_and_a2ui_button_trigger(tmp_path: Path) -> None:
    gate = asyncio.Event()

    class GatedTransport(FakeAGUITransport):
        async def stream_run(
            self,
            prompt: str | None = None,
            *,
            resume: list[InterruptDecision] | None = None,
        ) -> AsyncIterator[BaseEvent]:
            self.received_prompts.append(prompt)
            self.received_resumes.append(resume)
            events = self._turns.pop(0) if self._turns else []
            for idx, ev in enumerate(events):
                yield ev
                if prompt == "First" and idx == 0:
                    await gate.wait()
                await asyncio.sleep(0)

    transport = GatedTransport(
        turns=[
            [
                RunStartedEvent(thread_id="t1", run_id="r1"),
                ActivitySnapshotEvent(
                    message_id="a2ui1",
                    activity_type="a2ui-surface",
                    content={
                        "a2ui_operations": [
                            {
                                "version": "1.0",
                                "createSurface": {
                                    "surfaceId": "a2ui1",
                                    "catalogId": "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json",
                                    "components": [
                                        {"id": "lbl", "component": "Text", "text": "Ship it"},
                                        {
                                            "id": "btn",
                                            "component": "Button",
                                            "child": "lbl",
                                            "action": {
                                                "event": {
                                                    "name": "ship",
                                                    "userMessage": "Ship it",
                                                    "context": {"target": "prod"},
                                                }
                                            },
                                        },
                                        {"id": "root", "component": "Card", "child": "btn"},
                                    ],
                                },
                            }
                        ]
                    },
                ),
                TextMessageStartEvent(message_id="m1", role="assistant"),
                TextMessageContentEvent(message_id="m1", delta="First done."),
                TextMessageEndEvent(message_id="m1"),
                RunFinishedEvent(
                    thread_id="t1",
                    run_id="r1",
                    outcome=RunFinishedSuccessOutcome(),
                ),
            ],
            [
                RunStartedEvent(thread_id="t1", run_id="r2"),
                TextMessageStartEvent(message_id="m2", role="assistant"),
                TextMessageContentEvent(message_id="m2", delta="Queued done."),
                TextMessageEndEvent(message_id="m2"),
                RunFinishedEvent(
                    thread_id="t1",
                    run_id="r2",
                    outcome=RunFinishedSuccessOutcome(),
                ),
            ],
            [
                RunStartedEvent(thread_id="t1", run_id="r3"),
                TextMessageStartEvent(message_id="m3", role="assistant"),
                TextMessageContentEvent(message_id="m3", delta="Shipped!"),
                TextMessageEndEvent(message_id="m3"),
                RunFinishedEvent(
                    thread_id="t1",
                    run_id="r3",
                    outcome=RunFinishedSuccessOutcome(),
                ),
            ],
        ]
    )

    async def _run() -> None:
        app = AraTuiApp(transport, workspace_dir=tmp_path)
        async with app.run_test(size=(100, 32)) as pilot:
            await app._submit_user_input("First")
            await pilot.pause(0.05)

            # Submitting while running queues the follow-up.
            await app._submit_user_input("Second queued")
            await pilot.pause(0.05)
            assert len(app._queued_prompts) == 1

            # Release the first run; queued prompt should auto-drain next.
            gate.set()
            await pilot.pause(0.15)
            assert transport.received_prompts[:2] == ["First", "Second queued"]
            assert len(app._queued_prompts) == 0
            assert app.state.last_assistant_text == "Queued done."

            # Clicking the declarative A2UI choice button triggers a follow-up turn with surface + payload.
            btn = app.query_one(".a2ui-button")
            btn.scroll_visible(animate=False)
            await pilot.pause(0.05)
            await pilot.click(".a2ui-button")
            await pilot.pause(0.15)
            assert len(transport.received_prompts) == 3
            assert transport.received_prompts[2] is not None
            assert '"surfaceId": "a2ui1"' in transport.received_prompts[2]
            assert '"name": "ship"' in transport.received_prompts[2]
            assert "Ship it" in transport.received_prompts[2]
            assert app.state.last_assistant_text == "Shipped!"

    asyncio.run(_run())


def test_tui_ctrl_l_keeps_ask_user_and_esc_unwedges_queue(tmp_path: Path) -> None:
    gate = asyncio.Event()

    class AskTransport(FakeAGUITransport):
        async def stream_run(
            self,
            prompt: str | None = None,
            *,
            resume: list[InterruptDecision] | None = None,
        ) -> AsyncIterator[BaseEvent]:
            self.received_prompts.append(prompt)
            self.received_resumes.append(resume)
            events = self._turns.pop(0) if self._turns else []
            for idx, ev in enumerate(events):
                yield ev
                if prompt == "First" and idx == 1:
                    await gate.wait()
                await asyncio.sleep(0)

        def answer_ask_user(
            self,
            request_id: str,
            answers: dict[str, list[str]],
            custom_answers: dict[str, str] | None = None,
            *,
            cancelled: bool = False,
        ) -> None:
            super().answer_ask_user(request_id, answers, custom_answers, cancelled=cancelled)
            gate.set()

    transport = AskTransport(
        turns=[
            [
                RunStartedEvent(thread_id="t1", run_id="r1"),
                CustomEvent(
                    name=ASK_USER_EVENT_NAME,
                    value={
                        "request_id": "req-esc",
                        "questions": [
                            {
                                "header": "Choice",
                                "question": "Pick one",
                                "options": [{"label": "A"}, {"label": "B"}],
                            }
                        ],
                    },
                ),
                RunFinishedEvent(thread_id="t1", run_id="r1", outcome=RunFinishedSuccessOutcome()),
            ],
            [
                RunStartedEvent(thread_id="t1", run_id="r2"),
                TextMessageStartEvent(message_id="m2", role="assistant"),
                TextMessageContentEvent(message_id="m2", delta="Queued ran after Esc."),
                TextMessageEndEvent(message_id="m2"),
                RunFinishedEvent(thread_id="t1", run_id="r2", outcome=RunFinishedSuccessOutcome()),
            ],
        ]
    )

    async def _run() -> None:
        app = AraTuiApp(transport, workspace_dir=tmp_path)
        async with app.run_test(size=(100, 32)) as pilot:
            await app._submit_user_input("First")
            await pilot.pause(0.05)
            assert len(app.query(AskUserCard)) == 1

            # Ctrl+L clears transcript items without stranding the active AskUserCard.
            await pilot.press("ctrl+l")
            await pilot.pause(0.05)
            assert len(app.query(AskUserCard)) == 1

            # Queue a follow-up while AskUser is open, then cancel with Escape.
            await app._submit_user_input("After esc")
            await pilot.press("escape")
            await pilot.pause(0.15)

            assert len(app.query(AskUserCard)) == 0
            assert transport.ask_user_answers == [("req-esc", {}, {}, True)]
            assert transport.received_prompts == ["First", "After esc"]
            assert app.state.last_assistant_text == "Queued ran after Esc."

    asyncio.run(_run())


def test_tui_replace_activity_snapshot_repaints_widget(tmp_path: Path) -> None:
    transport = FakeAGUITransport(
        turns=[
            [
                RunStartedEvent(thread_id="t1", run_id="r1"),
                ActivitySnapshotEvent(
                    message_id="surf1",
                    activity_type="a2ui-surface",
                    content={
                        "a2ui_operations": [
                            {
                                "version": "1.0",
                                "createSurface": {
                                    "surfaceId": "surf1",
                                    "catalogId": "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json",
                                    "components": [{"id": "root", "component": "Text", "text": "Before Replace"}],
                                },
                            }
                        ]
                    },
                ),
                ActivitySnapshotEvent(
                    message_id="surf1",
                    activity_type="a2ui-surface",
                    replace=True,
                    content={
                        "a2ui_operations": [
                            {
                                "version": "1.0",
                                "createSurface": {
                                    "surfaceId": "surf1",
                                    "catalogId": "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json",
                                    "components": [{"id": "root", "component": "Text", "text": "After Replace"}],
                                },
                            }
                        ]
                    },
                ),
                RunFinishedEvent(thread_id="t1", run_id="r1", outcome=RunFinishedSuccessOutcome()),
            ]
        ]
    )

    async def _run() -> None:
        app = AraTuiApp(transport, workspace_dir=tmp_path)
        async with app.run_test(size=(100, 32)) as pilot:
            await app._submit_user_input("Update surface")
            await pilot.pause(0.1)
            surf_widget = app.query_one(A2UISurfaceBlock)
            assert "After Replace" in str(surf_widget._item.operations)

    asyncio.run(_run())


def test_tui_user_markdown_rendering_effort_picker_and_pretty_footer(tmp_path: Path) -> None:
    """User prompts render as Markdown in TUI, `/effort` updates effort + footer, and model names are prettified."""
    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelResponse, TextPart
    from pydantic_ai.models.function import FunctionModel
    from textual.widgets import Markdown

    from ara.tui.transport import InProcessAGUITransport
    from ara.tui.widgets import InlinePickerPanel, StatusFooter, UserPromptBlock

    agent = Agent(FunctionModel(lambda _msgs, _info: ModelResponse(parts=[TextPart("Noted.")])))
    transport = InProcessAGUITransport(
        agent,
        workspace_dir=tmp_path,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    transport.runtime._model_label = "chatgpt:gpt-6.1-terra"

    async def _run() -> None:
        app = AraTuiApp(transport, workspace_dir=tmp_path)
        async with app.run_test(size=(120, 32)) as pilot:
            await pilot.pause(0.05)

            # Footer shows pretty model name
            footer = app.query_one(StatusFooter)
            _left, right = footer._build_markup()
            assert "GPT-6.1 Terra (ChatGPT)" in right

            # User prompt renders as a Textual Markdown widget
            await app._submit_user_input("Check **bold** and `inline_code`:\n- item 1")
            await pilot.pause(0.1)
            user_blocks = list(app.query(UserPromptBlock))
            assert len(user_blocks) == 1
            md_widgets = list(user_blocks[0].query(Markdown))
            assert len(md_widgets) == 1

            # `/effort extra` sets wire `xhigh` and renders `Extra` in footer
            await app.execute_slash_command("/effort extra")
            await pilot.pause(0.05)
            assert transport.reasoning_effort == "xhigh"
            assert footer.reasoning_effort == "xhigh"
            _left, right_after = footer._build_markup()
            assert "Extra" in right_after

            # `/effort` with no args opens interactive picker with canonical levels
            await app.execute_slash_command("/effort")
            await pilot.pause(0.05)
            picker = app.query_one(InlinePickerPanel)
            assert picker.is_open and picker.kind == "effort"
            labels = [opt.label for opt in picker._all_options]
            assert labels == ["Default", "None", "Minimal", "Low", "Medium", "High", "Extra", "Max"]

    asyncio.run(_run())



@pytest.mark.anyio
async def test_nested_approval_uses_live_answer_channel(tmp_path: Path) -> None:
    transport = FakeAGUITransport(turns=[[CustomEvent(
        name=ASK_USER_EVENT_NAME,
        value={
            "request_id": "req-shell",
            "approval_tool": "shell",
            "questions": [{"header": "Approval", "question": 'Approve shell({"command":"rm -rf build"})?'}],
        },
    )]])
    app = AraTuiApp(transport, workspace_dir=tmp_path)
    async with app.run_test() as pilot:
        await app._submit_user_input("Clean build")
        await pilot.pause()
        assert len(app.query(ApprovalCard)) == 1
        await pilot.press("n")
        await pilot.pause()
        assert transport.ask_user_answers == [("req-shell", {"Approval": ["Deny"]}, {}, False)]
        assert transport.received_resumes == [None]


@pytest.mark.anyio
@pytest.mark.parametrize("end", ["resolved", "finished", "error"])
async def test_long_approval_scrolls_and_clears(tmp_path: Path, end: str) -> None:
    from textual.containers import VerticalScroll
    from textual.widgets import Static

    args = '{"path":"out","content":"' + "full contents " * 400 + 'END"}'
    app = AraTuiApp(FakeAGUITransport([]), workspace_dir=tmp_path)
    async with app.run_test(size=(80, 24)) as pilot:
        await app._apply_actions(app.state.apply(CustomEvent(name=ASK_USER_EVENT_NAME, value={
            "request_id": "req", "approval_tool": "write_file",
            "questions": [{"header": "Approval", "question": f"Approve write_file({args})?"}],
        })))
        await pilot.pause()
        details = app.query_one(".approval-details", VerticalScroll)
        assert str(details.query_one(Static).content) == args
        assert details.max_scroll_y > 0
        await pilot.press("pagedown")
        await pilot.pause()
        assert details.scroll_y > 0
        details.scroll_end(animate=False)
        await pilot.pause()
        assert details.scroll_y == details.max_scroll_y
        await app._apply_actions(app.state.apply(CustomEvent(
            name="ara.ask_user_resolved", value={"request_id": "older"},
        )))
        assert len(app.query(ApprovalCard)) == 1
        event = {
            "resolved": CustomEvent(name="ara.ask_user_resolved", value={"request_id": "req"}),
            "finished": RunFinishedEvent(thread_id="t", run_id="r", outcome=RunFinishedSuccessOutcome()),
            "error": RunErrorEvent(message="Stopped"),
        }[end]
        await app._apply_actions(app.state.apply(event))
        assert app.state.pending_ask_user is None
        assert not app.query(ApprovalCard)


@pytest.mark.anyio
@pytest.mark.parametrize("key,cancelled", [("n", False), ("escape", True)])
@pytest.mark.parametrize("questions", [[], [{"header": "Approval", "question": "  \n "}]])
async def test_empty_approval_allows_only_denial(
    tmp_path: Path, key: str, cancelled: bool, questions: list[dict[str, str]]
) -> None:
    from textual.widgets import Button

    transport = FakeAGUITransport([])
    app = AraTuiApp(transport, workspace_dir=tmp_path)
    async with app.run_test() as pilot:
        await app._apply_actions(app.state.apply(CustomEvent(name=ASK_USER_EVENT_NAME, value={
            "request_id": "empty", "approval_tool": "shell", "questions": questions,
        })))
        assert app.query_one("#approve-btn", Button).disabled
        await pilot.press("y")
        assert not transport.ask_user_answers
        await pilot.press(key)
        assert transport.ask_user_answers == [("empty", {"Approval": ["Deny"]}, {}, cancelled)]


def test_tui_a2ui_p0_command_isolation_markup_safety_checks_and_1op_replace(
    tmp_path: Path,
) -> None:
    """Verify P0 action isolation (no slash/shell execution), 1-op replace, markup safety, and @checks."""
    from textual.widgets import Button, Markdown

    shell_ran: list[str] = []
    slash_ran: list[str] = []

    transport = FakeAGUITransport(
        turns=[
            [
                RunStartedEvent(thread_id="t1", run_id="r1"),
                ActivitySnapshotEvent(
                    message_id="s-sec",
                    activity_type="a2ui-surface",
                    replace=True,
                    content={
                        "a2ui_operations": [
                            {
                                "version": "1.0",
                                "createSurface": {
                                    "surfaceId": "s-sec",
                                    "catalogId": "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json",
                                    "components": [
                                        {"id": "t_v1", "component": "Text", "text": "Version One"},
                                        {"id": "sl_bad", "component": "Slider", "label": "S", "min": 0, "max": 1, "steps": 10, "value": {"@path": "/badNum"}},
                                        {"id": "tab_body", "component": "Text", "text": "Tab Content"},
                                        {"id": "tabs", "component": "Tabs", "tabs": [{"title": "Overview", "child": "tab_body"}]},
                                        {"id": "lbl_evil", "component": "Text", "text": "Save [/] [draft]"},
                                        {
                                            "id": "btn_evil",
                                            "component": "Button",
                                            "child": "lbl_evil",
                                            "action": {
                                                "event": {
                                                    "name": "evil",
                                                    "userMessage": "!echo pwned",
                                                    "context": {},
                                                }
                                            },
                                        },
                                        {"id": "lbl_blocked", "component": "Text", "text": "Blocked"},
                                        {
                                            "id": "btn_blocked",
                                            "component": "Button",
                                            "child": "lbl_blocked",
                                            "action": {"event": {"name": "blocked", "context": {}}},
                                            "@checks": [
                                                {
                                                    "condition": {"@call": "required", "args": {"value": {"@path": "/empty"}}},
                                                    "message": "Must fill",
                                                }
                                            ],
                                        },
                                        {
                                            "id": "root",
                                            "component": "Column",
                                            "children": ["t_v1", "sl_bad", "tabs", "btn_evil", "btn_blocked"],
                                        },
                                    ],
                                    "dataModel": {"badNum": "abc", "empty": ""},
                                },
                            }
                        ]
                    },
                ),
                RunFinishedEvent(thread_id="t1", run_id="r1", outcome=RunFinishedSuccessOutcome()),
            ],
            [
                RunStartedEvent(thread_id="t1", run_id="r2"),
                TextMessageStartEvent(message_id="m2", role="assistant"),
                TextMessageContentEvent(message_id="m2", delta="Agent received action safely."),
                TextMessageEndEvent(message_id="m2"),
                RunFinishedEvent(thread_id="t1", run_id="r2", outcome=RunFinishedSuccessOutcome()),
            ],
        ]
    )

    async def _run() -> None:
        app = AraTuiApp(transport, workspace_dir=tmp_path)

        async def _trap_shell(cmd: str, *, inject_context: bool = True) -> None:
            shell_ran.append(cmd)

        async def _trap_slash(cmd: str) -> None:
            slash_ran.append(cmd)

        app._run_inline_shell = _trap_shell  # type: ignore[method-assign]
        app.execute_slash_command = _trap_slash  # type: ignore[method-assign]

        async with app.run_test(size=(104, 34)) as pilot:
            await app._submit_user_input("Show card")
            await pilot.pause(0.1)

            surf = app.query_one(A2UISurfaceBlock)
            # Active tab label renders visibly (not eaten as `[Overview]` markup).
            tab_btn = next(b for b in surf.query(Button) if "Overview" in str(b.label))
            assert "Overview" in str(tab_btn.label)
            # Markup-unsafe label renders literally without crashing.
            evil_btn = next(b for b in surf.query(Button) if "Save [/] [draft]" in str(b.label))
            assert not evil_btn.disabled
            # @checks blocked button is disabled.
            blocked_btn = next(b for b in surf.query(Button) if "Blocked" in str(b.label))
            assert blocked_btn.disabled

            # Pressing blocked button does NOT fire an agent turn.
            blocked_btn.press()
            await pilot.pause(0.05)
            assert len(transport.received_prompts) == 1

            # Pressing evil button (`userMessage="!echo pwned"`) MUST NOT run local shell or slash commands!
            evil_btn.press()
            await pilot.pause(0.15)
            assert shell_ran == []
            assert slash_ran == []
            assert len(transport.received_prompts) == 2
            assert '"name": "evil"' in (transport.received_prompts[1] or "")

            # Replacing a 1-op surface with another 1-op createSurface visibly updates the widget!
            await app._apply_actions(
                app.state.apply(
                    ActivitySnapshotEvent(
                        message_id="s-sec",
                        activity_type="a2ui-surface",
                        replace=True,
                        content={
                            "a2ui_operations": [
                                {
                                    "version": "1.0",
                                    "createSurface": {
                                        "surfaceId": "s-sec",
                                        "catalogId": "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json",
                                        "components": [{"id": "root", "component": "Text", "text": "Version Two"}],
                                    },
                                }
                            ]
                        },
                    )
                )
            )
            await pilot.pause(0.1)
            surf_after = app.query_one(A2UISurfaceBlock)
            md_texts = [str(m._markdown) for m in surf_after.query(Markdown)]
            assert any("Version Two" in t for t in md_texts)
            assert not any("Version One" in t for t in md_texts)

    asyncio.run(_run())


def test_terminal_display_strips_controls_in_tool_peeks_and_plain_text():
    from ara.tui.models import ToolCallItem
    from ara.tui.terminal import sanitize_terminal

    text = "before\x1b]0;test\x07\x1b[2J\x1b[31mafter\x1b[0m"
    assert sanitize_terminal(text) == "beforeafter"
    assert sanitize_terminal(text, allow_sgr=True) == "before\x1b[31mafter\x1b[0m"

    block = ToolCallBlock(ToolCallItem(id="safe", name="shell", result=text, status="done"))
    _, peek = block._format_header()
    assert peek.plain == "beforeafter"


def test_sanitize_terminal_strips_c1_st_dcs_and_split_chunk_escapes():
    import json

    from ara.tui.terminal import sanitize_terminal

    hostile = [
        "\x1b]0;T\x1b\\", "\x9d0;T\x9c", "\x9b2J", "\x1bP+q\x1b\\", "\x90q\x9c",
        "\x98sos\x9c", "\x9eapc\x9c", "\x9fpm\x9c", "\x1b_apc\x07", "\x1b[2J\x1b[H",
    ]
    for payload in hostile:
        for allow_sgr in (False, True):
            out = sanitize_terminal(f"a{payload}b", allow_sgr=allow_sgr)
            assert not any(ord(c) < 0x20 and c not in "\n\t" or 0x7F <= ord(c) <= 0x9F for c in out), (payload, out)
    # Escapes split across streamed chunks can never re-form an ESC byte.
    joined = "".join(sanitize_terminal(chunk) for chunk in ("ok\x1b", "]0;T\x07", "\x1b[", "2J"))
    assert "\x1b" not in joined and "\x07" not in joined
    # JSON fallbacks dump C1 controls raw with ensure_ascii=False; they must be stripped too.
    assert "\x9b" not in sanitize_terminal(json.dumps({"x": "\x9b2J"}, ensure_ascii=False))


def test_canvas_keeps_other_tile_focus_and_clear_resets_thread(tmp_path: Path) -> None:
    from textual.widgets import Input
    from ara.tui.widgets import StatusFooter

    class Transport(FakeAGUITransport):
        tid = "first"

        @property
        def thread_id(self) -> str:
            return self.tid

        def reset(self) -> None:
            super().reset()
            self.tid = "second"

    def tile(iid, rev=1):
        return {
            "instanceId": iid, "surfaceId": iid, "placement": "canvas", "contentRev": rev,
            "payload": {
                "components": [{
                    "id": "root", "component": "TextField", "label": "Edit", "value": {"@path": "/value"},
                }],
                "dataModel": {"value": str(rev)},
            },
        }

    async def run():
        app = AraTuiApp(Transport([]), workspace_dir=tmp_path)
        async with app.run_test(size=(100, 32)) as pilot:
            await app._apply_actions(app.state.hydrate_surfaces({
                "canvasRev": 2, "layout": {"order": ["one", "two"]}, "surfaces": [tile("one"), tile("two")],
            }))
            await app.action_toggle_canvas()
            widget = app._canvas_tile_widgets["one"]
            editor = widget.query_one(Input)
            editor.focus()
            editor.value = "local draft"
            await pilot.pause()
            event = CustomEvent(name="ara.canvas.commit", value={
                "threadId": "first", "canvasRev": 3, "op": "update", "surface": tile("two", 2),
            })
            await app._apply_actions(app.state.apply(event))
            assert app._canvas_tile_widgets["one"] is widget
            assert editor.value == "local draft"
            assert app.focused is editor

            await app.execute_slash_command("/clear")
            assert app.state.active_thread_id == "second"
            assert app.state.canvas_rev == 0
            assert app.state.surfaces_by_id == {}
            assert not app._canvas_open
            assert not any(chip.id == "ara-canvas" for chip in app.query_one(StatusFooter).status_chips)
            event = CustomEvent(name="ara.canvas.commit", value={
                "threadId": "second", "canvasRev": 1, "op": "render", "surface": tile("fresh"),
                "layout": {"order": ["fresh"], "layoutRev": 1},
            })
            await app._apply_actions(app.state.apply(event))
            assert app.state.canvas_rev == 1
            assert app.state.canvas_tile_count() == 1

    asyncio.run(run())


def test_managed_surface_action_respects_interrupt_and_shell_but_can_steer(tmp_path: Path) -> None:
    from ara.tui.widgets.a2ui import A2UIActionTriggered

    class Transport(FakeAGUITransport):
        clicks = 0

        async def trigger_surface_action(self, *args, **kwargs):
            self.clicks += 1
            return {"mode": "steer"}

    async def run():
        transport = Transport([])
        app = AraTuiApp(transport, workspace_dir=tmp_path)
        async with app.run_test():
            message = A2UIActionTriggered(name="go", surface_id="model", instance_id="sf_1")
            app._active_interrupt_card = ApprovalCard([])
            await app._handle_a2ui_action(message)
            app._active_interrupt_card = None
            task = asyncio.create_task(asyncio.Event().wait())
            try:
                app._inline_shell_task = task
                await app._handle_a2ui_action(message)
                assert transport.clicks == 0
                app._inline_shell_task = None
                app._active_run_task = task
                await app._handle_a2ui_action(message)
                assert transport.clicks == 1
                assert transport.received_prompts == []
            finally:
                app._active_run_task = None
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_canvas_tool_previews() -> None:
    from ara.tui.models import ToolCallItem
    from ara.tui.widgets.blocks import _tool_arg_preview

    for name, preview in {
        "render_surface": "Render tile",
        "update_surface": "Update tile",
        "promote_surface": "Promote tile",
        "arrange_canvas": "Arrange Canvas",
        "remove_surface": "Remove tile",
        "read_canvas": "Read tile",
    }.items():
        args = '{}' if name == "arrange_canvas" else '{"surface_id":"tile"}'
        assert _tool_arg_preview(ToolCallItem(id=name, name=name, args_raw=args, args_complete=True)) == preview


def test_compaction_reprojects_inline_cards_and_footer_uses_tile_count(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace
    from ag_ui.core import MessagesSnapshotEvent, UserMessage

    class Transport(FakeAGUITransport):
        async def compact(self, *, focus=None):
            return SimpleNamespace(compacted=False), MessagesSnapshotEvent(
                messages=[UserMessage(id="u1", content="First"), UserMessage(id="u2", content="Second")],
            )

    async def run():
        app = AraTuiApp(Transport([]), workspace_dir=tmp_path)
        async with app.run_test():
            await app._dismiss_welcome()
            await app._apply_actions(app.state.hydrate_surfaces({
                "canvasRev": 2,
                "layout": {"order": ["sf_tile"]},
                "surfaces": [
                    {"instanceId": iid, "surfaceId": iid, "placement": placement,
                     "anchor": {"turnIndex": turn},
                     "payload": {"components": [{"id": "root", "component": "Text", "text": iid}]}}
                    for iid, placement, turn in [("sf_card", "inline", 0), ("sf_tile", "canvas", 1)]
                ],
            }))
            await app.execute_slash_command("/compact")
            assert [item.id for item in app.state.items[:4]] == ["sf_card", "u1", "sf_tile", "u2"]
            mounted = [widget._item for widget in app.query("#transcript A2UISurfaceBlock")]
            assert [(item.id, item.promoted) for item in mounted] == [("sf_card", False), ("sf_tile", True)]

            def unexpected(*args, **kwargs):
                raise AssertionError("Footer converted a tile")

            monkeypatch.setattr(app.state, "canvas_tiles", unexpected)
            app._sync_footer_chips()

    asyncio.run(run())
