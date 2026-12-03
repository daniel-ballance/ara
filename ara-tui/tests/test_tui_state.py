"""Unit tests for the pure AG-UI 1.0 TranscriptState reducer."""

from __future__ import annotations

from ag_ui.core import (
    ActivityDeltaEvent,
    ActivitySnapshotEvent,
    CustomEvent,
    Interrupt,
    ReasoningEndEvent,
    ReasoningMessageContentEvent,
    ReasoningMessageEndEvent,
    ReasoningMessageStartEvent,
    ReasoningStartEvent,
    RunErrorEvent,
    RunFinishedCancelledOutcome,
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

from ara.tui.models import (
    A2UISurfaceItem,
    AppendItemAction,
    AskUserRequestedAction,
    AssistantMessageItem,
    InterruptRequestedAction,
    McpAppItem,
    NoticeItem,
    ReasoningItem,
    RunStateChangedAction,
    ToolCallItem,
    UpdateItemAction,
    UsageUpdatedAction,
)
from ara.tui.state import ASK_USER_EVENT_NAME, TranscriptState


def test_text_and_reasoning_stream_with_usage() -> None:
    state = TranscriptState()

    actions = state.apply(RunStartedEvent(thread_id="t1", run_id="r1", timestamp=1000))
    assert state.is_running is True
    assert actions == [RunStateChangedAction(running=True, run_id="r1")]

    state.apply(ReasoningStartEvent(message_id="rs1", timestamp=1000))
    state.apply(ReasoningMessageStartEvent(message_id="rs1", role="reasoning", timestamp=1000))
    state.apply(ReasoningMessageContentEvent(message_id="rs1", delta="Checking ", timestamp=1200))
    state.apply(ReasoningMessageContentEvent(message_id="rs1", delta="files.", timestamp=1500))
    state.apply(ReasoningMessageEndEvent(message_id="rs1", timestamp=2500))
    state.apply(ReasoningEndEvent(message_id="rs1", timestamp=2500))

    reasoning = state.get_item("rs1")
    assert isinstance(reasoning, ReasoningItem)
    assert reasoning.text == "Checking files."
    assert reasoning.done is True
    assert reasoning.duration_seconds == 1.5

    start_actions = state.apply(TextMessageStartEvent(message_id="m1", role="assistant"))
    assert len(start_actions) == 1
    assert isinstance(start_actions[0], AppendItemAction)

    delta_actions = state.apply(TextMessageContentEvent(message_id="m1", delta="Hello "))
    assert len(delta_actions) == 1
    assert isinstance(delta_actions[0], UpdateItemAction)
    assert delta_actions[0].item_id == "m1"
    assert delta_actions[0].delta == "Hello "
    state.apply(TextMessageContentEvent(message_id="m1", delta="world!"))
    end_actions = state.apply(TextMessageEndEvent(message_id="m1"))
    assert len(end_actions) == 1
    assert isinstance(end_actions[0], UpdateItemAction)
    assert end_actions[0].done is True

    msg = state.get_item("m1")
    assert isinstance(msg, AssistantMessageItem)
    assert msg.text == "Hello world!"
    assert msg.done is True
    assert state.last_assistant_text == "Hello world!"

    fin_actions = state.apply(
        RunFinishedEvent(
            thread_id="t1",
            run_id="r1",
            outcome=RunFinishedSuccessOutcome(),
            usage=[
                TokenUsage(
                    provider="anthropic",
                    model="claude-sonnet-4-6",
                    input_tokens=1200,
                    output_tokens=300,
                    total_tokens=1500,
                    reasoning_tokens=100,
                )
            ],
        )
    )
    assert state.is_running is False
    assert state.usage.total_tokens == 1500
    assert state.usage.last_input_tokens == 1200
    assert any(isinstance(a, UsageUpdatedAction) for a in fin_actions)
    assert fin_actions[-1] == RunStateChangedAction(running=False, run_id=None)


def test_tool_call_lifecycle_and_summary() -> None:
    state = TranscriptState()
    state.apply(ToolCallStartEvent(tool_call_id="tc1", tool_call_name="run_code"))
    state.apply(ToolCallArgsEvent(tool_call_id="tc1", delta='{"code": "await read_file(\\"a.py\\")'))
    state.apply(ToolCallArgsEvent(tool_call_id="tc1", delta='\\nprint(1)"}'))
    state.apply(ToolCallEndEvent(tool_call_id="tc1"))

    item = state.get_item("tc1")
    assert isinstance(item, ToolCallItem)
    assert item.status == "running"
    assert item.summary == 'await read_file("a.py")'

    state.apply(
        ToolCallResultEvent(
            message_id="tr1",
            tool_call_id="tc1",
            content="ok",
            role="tool",
        )
    )
    assert item.status == "done"
    assert item.result == "ok"


def test_interrupt_cancelled_and_error_outcomes() -> None:
    state = TranscriptState()
    state.apply(RunStartedEvent(thread_id="t1", run_id="r1"))
    intr_actions = state.apply(
        RunFinishedEvent(
            thread_id="t1",
            run_id="r1",
            outcome=RunFinishedInterruptOutcome(
                interrupts=[
                    Interrupt(
                        id="approval:tc1",
                        reason="tool_call",
                        tool_call_id="tc1",
                        message='Approve shell({"command": "rm -rf /tmp/x"})?',
                    )
                ]
            ),
        )
    )
    assert len(state.pending_interrupts) == 1
    assert state.pending_interrupts[0].id == "approval:tc1"
    assert any(isinstance(a, InterruptRequestedAction) for a in intr_actions)

    state.clear_pending_interrupts()
    state.apply(RunStartedEvent(thread_id="t1", run_id="r2"))
    cancel_actions = state.apply(
        RunFinishedEvent(
            thread_id="t1",
            run_id="r2",
            outcome=RunFinishedCancelledOutcome(),
        )
    )
    assert any(
        isinstance(a, AppendItemAction)
        and isinstance(a.item, NoticeItem)
        and a.item.level == "warning"
        for a in cancel_actions
    )

    err_actions = state.apply(RunErrorEvent(message="boom", code="E_TEST"))
    assert any(
        isinstance(a, AppendItemAction)
        and isinstance(a.item, NoticeItem)
        and a.item.level == "error"
        and "E_TEST" in a.item.text
        for a in err_actions
    )


def test_mcp_apps_a2ui_delta_and_ask_user() -> None:
    state = TranscriptState()

    state.apply(
        ActivitySnapshotEvent(
            message_id="app1",
            activity_type="mcp-apps",
            content={
                "resourceUri": "ui://workbench/notes",
                "serverId": "workbench",
                "toolInput": {"tag": "todo"},
                "result": {"structuredContent": {"count": 2}},
            },
        )
    )
    mcp_item = state.get_item("app1")
    assert isinstance(mcp_item, McpAppItem)
    assert mcp_item.resource_uri == "ui://workbench/notes"
    assert mcp_item.server_id == "workbench"

    from ara.core.a2ui import (
        A2UI_ACTIVITY_TYPE,
        A2UI_OPERATIONS_KEY,
        build_create_surface,
        build_delete_surface,
        build_update_data_model,
        ui,
    )
    from ara.tui.models import RemoveItemAction

    state.apply(
        ActivitySnapshotEvent(
            message_id="surf1",
            activity_type=A2UI_ACTIVITY_TYPE,
            content={
                A2UI_OPERATIONS_KEY: [
                    build_create_surface(
                        "surf1",
                        root=ui.Card(child=ui.Text(text=ui.DataBinding(path="/status"))),
                        data_model={"status": "Deployment Summary"},
                    )
                ]
            },
        )
    )
    surf = state.get_item("surf1")
    assert isinstance(surf, A2UISurfaceItem)
    assert len(surf.operations) == 1

    update_actions = state.apply(
        ActivitySnapshotEvent(
            message_id="surf1",
            activity_type=A2UI_ACTIVITY_TYPE,
            replace=False,
            content={
                A2UI_OPERATIONS_KEY: [
                    build_update_data_model("surf1", path="/status", value="Deployment Complete")
                ]
            },
        )
    )
    assert len(update_actions) == 1
    assert isinstance(update_actions[0], UpdateItemAction)
    assert update_actions[0].item_id == "surf1"
    assert len(surf.operations) == 2

    replace_actions = state.apply(
        ActivitySnapshotEvent(
            message_id="surf1",
            activity_type=A2UI_ACTIVITY_TYPE,
            replace=True,
            content={
                A2UI_OPERATIONS_KEY: [
                    build_create_surface("surf1", root=ui.Text(text="Replaced Title"))
                ]
            },
        )
    )
    assert len(replace_actions) == 1
    assert isinstance(replace_actions[0], UpdateItemAction)
    assert isinstance(replace_actions[0].item, A2UISurfaceItem)
    assert len(replace_actions[0].item.operations) == 1

    delete_actions = state.apply(
        ActivitySnapshotEvent(
            message_id="surf1",
            activity_type=A2UI_ACTIVITY_TYPE,
            replace=False,
            content={A2UI_OPERATIONS_KEY: [build_delete_surface("surf1")]},
        )
    )
    assert len(delete_actions) == 1
    assert isinstance(delete_actions[0], RemoveItemAction)
    assert state.get_item("surf1") is None

    ask_actions = state.apply(
        CustomEvent(
            name=ASK_USER_EVENT_NAME,
            value={
                "request_id": "q1",
                "questions": [
                    {
                        "header": "Target",
                        "question": "Pick an environment",
                        "options": [{"label": "Staging"}, {"label": "Prod"}],
                    }
                ],
            },
        )
    )
    assert state.pending_ask_user is not None
    assert state.pending_ask_user.request_id == "q1"
    assert len(ask_actions) == 1
    assert isinstance(ask_actions[0], AskUserRequestedAction)


def test_cancel_settles_tools_even_when_arguments_are_incomplete():
    state = TranscriptState()
    state.apply(RunStartedEvent(thread_id="t1", run_id="r1"))
    state.apply(ToolCallStartEvent(tool_call_id="t", tool_call_name="run_code"))
    state.apply(RunFinishedEvent(
        thread_id="t1", run_id="r1", outcome=RunFinishedCancelledOutcome(),
    ))
    tool = next(item for item in state.items if isinstance(item, ToolCallItem))
    assert tool.status == "error"
    assert "Cancelled" in tool.result


def test_run_error_settles_running_tools():
    from ag_ui.core import RunErrorEvent

    state = TranscriptState()
    state.apply(RunStartedEvent(thread_id="t1", run_id="r1"))
    state.apply(ToolCallStartEvent(tool_call_id="t", tool_call_name="shell"))
    state.apply(RunErrorEvent(message="worker died"))
    tool = next(item for item in state.items if isinstance(item, ToolCallItem))
    assert tool.status == "error"
    assert "failed" in tool.result


def test_canvas_gap_persists_and_other_thread_is_ignored() -> None:
    from ara.tui.models import CanvasUpdatedAction

    state = TranscriptState()
    state.active_thread_id = "a"

    def commit(rev, thread_id="a"):
        return state.apply(CustomEvent(name="ara.canvas.commit", value={"canvasRev": rev, "threadId": thread_id}))

    assert not commit(10, "b")
    assert state.canvas_rev == 0
    assert not commit(1)[-1].needs_resync
    assert commit(3)[-1].needs_resync
    assert commit(4)[-1].needs_resync
    assert not state.hydrate_surfaces({"canvasRev": 3, "threadId": "a"})
    assert state.canvas_needs_resync
    actions = state.hydrate_surfaces({"canvasRev": 4, "threadId": "a"})
    assert isinstance(actions[-1], CanvasUpdatedAction)
    assert not state.canvas_needs_resync
    assert not commit(5)[-1].needs_resync


def test_surface_hydration_anchors_cards_and_skips_malformed_tile() -> None:
    from ara.tui.models import RemoveItemAction

    state = TranscriptState()
    state.add_user_prompt("First", item_id="u1")
    state.apply(ToolCallStartEvent(tool_call_id="tool", tool_call_name="render_surface"))
    state.add_user_prompt("Second", item_id="u2")

    def record(iid, placement, anchor=None, components=None):
        return {
            "instanceId": iid, "surfaceId": iid, "placement": placement, "anchor": anchor,
            "payload": {"components": components or [{"id": "root", "component": "Text", "text": "Hello"}]},
        }

    records = [
        record("command", "inline", {"turnIndex": 0}),
        record("promoted", "canvas", {"toolCallId": "tool"}),
        record("tile", "canvas"),
        record("bad", "canvas", components=42),
    ]
    layout = {"order": ["promoted", "bad", "tile"]}
    state.hydrate_surfaces({"canvasRev": 1, "layout": layout, "surfaces": records})
    assert [item.id for item in state.items] == ["command", "u1", "tool", "promoted", "u2"]
    assert [tile.id for tile in state.canvas_tiles()] == ["promoted", "tile"]
    actions = state.hydrate_surfaces({"canvasRev": 2, "layout": layout, "surfaces": records[1:]})
    assert any(isinstance(action, RemoveItemAction) and action.item_id == "command" for action in actions)


def test_surface_action_chip_reads_the_full_header_line() -> None:
    from pydantic_core import to_json

    label = "/clear\n!shell ]]"
    meta = {"surfaceId": "model", "actionId": "click", "label": label, "title": "Title ]]"}
    encoded = to_json(meta).decode().replace("]]", r"\u005d\u005d")
    state = TranscriptState()
    actions = state.add_user_prompt(f"[[ara:surface-action {encoded}]]\nDetails")
    assert isinstance(actions[0].item, NoticeItem)
    assert label in actions[0].item.text
