"""Canvas activity, viewport leases, and page navigation through Textual and the thread journal."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import CustomEvent
from conftest import CanvasTestTransport, canvas_projection, canvas_tile, serve_asgi, wait_for_ui
from fastmcp import FastMCP
from pydantic_ai import Agent
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.messages import ModelMessage
from textual.widgets import Input, Static

from ara.core.canvas_templates import CanvasTemplateSpec, save_canvas_template_file
from ara.core.mcp_plugin import MCPServerConfig, create_mcp_extension
from ara.core.plugins import PluginRegistry
from ara.core.protocol import CANVAS_ACTIVITY_EVENT_NAME, CANVAS_COMMIT_EVENT_NAME, CANVAS_PRESENCE_EVENT_NAME
from ara.core.server import create_agui_app
from ara.core.session import AraRuntime
from ara.trust import trust_workspace
from ara.tui.app import AraTuiApp
from ara.tui.transport import HttpAGUITransport, InProcessAGUITransport
from ara.tui.widgets import A2UIActionTriggered, A2UICanvasControlRequested, Composer
from ara.tui.widgets.canvas_confirm import CanvasConfirmCard
from ara.tui.widgets.canvas_header import CanvasPageTab
from ara.tui.widgets.pickers import InlinePickerPanel


def activity(phase: str, *, call_id: str = "call", actor: str = "model") -> dict[str, Any]:
    return {
        "instanceId": "job", "surfaceId": "job", "pageId": "other", "callId": call_id,
        "actionId": "run", "actor": actor, "tool": "workbench:status",
        "phase": phase, "argsPreview": {"job": 2}, **({"durationMs": 1200} if phase != "running" else {}),
    }


@pytest.mark.parametrize("phase", ["completed", "failed", "cancelled"])
def test_activity_retires_running_call_and_shows_agent_page(tmp_path: Path, phase: str) -> None:
    async def run() -> None:
        transport = CanvasTestTransport(canvas_tile("tile"), canvas_tile("job", "other"))
        app = AraTuiApp(transport, workspace_dir=tmp_path, layout="canvas-first")
        async with app.run_test(size=(100, 30)) as pilot:
            await app.execute_slash_command("/canvas follow off")
            transport.emit(CANVAS_ACTIVITY_EVENT_NAME, **activity("running"))
            line = app.query_one(".canvas-activity", Static)
            await wait_for_ui(pilot, lambda: "● model workbench:status" in str(line.render()))
            assert "job=2" in str(line.render())
            assert "agent on [bold]Other[/bold]" in str(app.query_one(".canvas-status", Static).render())
            assert app.query_one(".canvas-agent-page", CanvasPageTab).page_id == "other"
            assert app.state.resolved_active_page_id() == "main"
            transport.emit(CANVAS_ACTIVITY_EVENT_NAME, **activity(phase))
            transport.emit(CANVAS_ACTIVITY_EVENT_NAME, **activity("running"))
            await wait_for_ui(pilot, lambda: phase in str(line.render()))
            assert "1.2s" in str(line.render()) and "●" not in str(line.render())
            assert not app._canvas.activity.running
    asyncio.run(run())


def test_follow_defers_until_confirmation_and_tile_input_end(tmp_path: Path) -> None:
    class Transport(CanvasTestTransport):
        async def trigger_surface_action(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "ok": False, "code": "confirmation_required",
                "confirmation": {"tool": "tool", "args": {}, "confirmationToken": "token"},
            }

    async def run() -> None:
        transport = Transport(canvas_tile("tile"), canvas_tile("job", "other"))
        app = AraTuiApp(transport, workspace_dir=tmp_path, layout="canvas-first")
        async with app.run_test() as pilot:
            app.post_message(A2UIActionTriggered(name="run", surface_id="tile", instance_id="tile"))
            await wait_for_ui(pilot, lambda: app.query(CanvasConfirmCard))
            transport.emit(CANVAS_ACTIVITY_EVENT_NAME, **activity("running"))
            await wait_for_ui(pilot, lambda: app.query_one(".canvas-activity").display)
            assert app.state.resolved_active_page_id() == "main"
            await pilot.press("escape")
            await wait_for_ui(pilot, lambda: app.state.resolved_active_page_id() == "other")
            assert not app.query(CanvasConfirmCard) and app.state.resolved_active_page_id() == "other"

            await app.execute_slash_command("/canvas page main")
            app._canvas_tile_widgets["tile"].query_one(Input).focus()
            await pilot.pause()
            transport.emit(
                CANVAS_COMMIT_EVENT_NAME, canvasRev=2, op="update", actor="model",
                surface=canvas_tile("job", "other", revision=2),
            )
            await wait_for_ui(pilot, lambda: app.state.canvas_rev == 2)
            assert app.state.resolved_active_page_id() == "main"
            app.query_one(Composer).editor.focus()
            await wait_for_ui(pilot, lambda: app.state.resolved_active_page_id() == "other")
            assert app.state.resolved_active_page_id() == "other"

            await app.execute_slash_command("/canvas page main")
            await pilot.press("ctrl+g")
            transport.emit(CANVAS_ACTIVITY_EVENT_NAME, **activity("running", call_id="hidden"))
            await pilot.pause()
            assert not app._canvas_open and app.state.resolved_active_page_id() == "main"
    asyncio.run(run())


def test_presence_diff_and_leaving_on_close_switch_and_unmount(tmp_path: Path) -> None:
    async def run() -> None:
        transport = CanvasTestTransport(canvas_tile("tile"))
        app = AraTuiApp(transport, workspace_dir=tmp_path, layout="canvas-first")
        async with app.run_test() as pilot:
            await wait_for_ui(pilot, lambda: transport.presence_reports)
            initial = transport.presence_reports[0]
            assert initial["active_page_id"] == "main" and initial["focused_instance_id"] is None
            transport.emit(CANVAS_PRESENCE_EVENT_NAME, peers=[
                {"clientId": initial["client_id"], "clientKind": "tui"}, {"clientId": "web", "clientKind": "web"},
            ])
            header = app.query_one(".canvas-status", Static)
            await wait_for_ui(pilot, lambda: "1 peer" in str(header.render()))
            assert "1 peer" in str(header.render())
            app._canvas_tile_widgets["tile"].query_one(Input).focus()
            await wait_for_ui(pilot, lambda: transport.presence_reports[-1]["focused_instance_id"] == "tile")
            assert transport.presence_reports[-1]["focused_instance_id"] == "tile"
            await pilot.press("ctrl+g")
            await wait_for_ui(pilot, lambda: transport.presence_reports[-1]["leaving"])
            assert transport.presence_reports[-1]["leaving"]
            await pilot.press("ctrl+g")
            await wait_for_ui(pilot, lambda: not transport.presence_reports[-1]["leaving"])
            previous_thread = transport.thread_id
            await app.execute_slash_command("/clear")
            await wait_for_ui(pilot, lambda: transport.presence_reports[-1]["thread_id"] == transport.thread_id)
            assert any(r["leaving"] and r["thread_id"] == previous_thread for r in transport.presence_reports)
        assert transport.presence_reports[-1]["leaving"]
        assert transport.presence_reports[-1]["thread_id"] == transport.thread_id
    asyncio.run(run())


def test_cross_page_jump_reorder_and_searchable_tabs(tmp_path: Path) -> None:
    class Transport(CanvasTestTransport):
        arranged: tuple[list[str], dict[str, Any]] | None = None

        async def arrange_canvas(self, order: list[str], **kwargs: Any) -> dict[str, Any]:
            self.arranged = order, kwargs
            projection = canvas_projection(canvas_tile("tile"), canvas_tile("next", "other"), canvas_tile("job", "other"))
            return {"threadId": self.thread_id, "canvasRev": 2, "op": "arrange", "layout": projection["layout"]}

    async def run() -> None:
        transport = Transport(canvas_tile("tile"), canvas_tile("job", "other"), canvas_tile("next", "other"))
        app = AraTuiApp(transport, workspace_dir=tmp_path)
        async with app.run_test() as pilot:
            app.post_message(A2UICanvasControlRequested(instance_id="job", op="jump"))
            await wait_for_ui(pilot, lambda: "job" in app._canvas_tile_widgets)
            assert app._canvas_open and app.state.resolved_active_page_id() == "other"
            app.post_message(A2UICanvasControlRequested(instance_id="job", op="move_down"))
            await wait_for_ui(pilot, lambda: transport.arranged)
            assert transport.arranged == (["next", "job"], {"page_id": "other", "expected_layout_rev": 1})
            assert app.state.canvas_order == ["tile", "next", "job"]

            main = next(tab for tab in app.query(CanvasPageTab) if tab.page_id == "main")
            await pilot.click(main)
            assert app.state.resolved_active_page_id() == "main"
            await app.execute_slash_command("/canvas page")
            assert app.query_one(InlinePickerPanel).is_open
            await pilot.press("o", "t", "h", "e", "r", "enter")
            assert app.state.resolved_active_page_id() == "other"
            await app.execute_slash_command("/canvas page prev")
            assert app.state.resolved_active_page_id() == "main"
            await app.execute_slash_command("/canvas page next")
            assert app.state.resolved_active_page_id() == "other"
    asyncio.run(run())


def test_local_and_remote_passive_journals_observe_canvas_during_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "config"))
    trust_workspace(tmp_path)
    tile = canvas_tile("tile")["payload"]
    save_canvas_template_file(
        CanvasTemplateSpec.model_validate({
            "name": "dashboard", "authoredBy": "model", "tiles": [{
                "id": "tile", **tile,
                "toolBindings": {"run": {"tool": "workbench:operate", "inputMap": {"name": "/name"}}},
            }],
        }),
        scope="workspace", workspace_dir=tmp_path,
    )

    async def run() -> None:
        release = asyncio.Event()

        async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
            await release.wait()
            yield "Finished"

        calls: list[str] = []
        server = FastMCP("workbench")

        @server.tool(annotations={"destructiveHint": True})
        async def operate(name: str) -> str:
            calls.append(name)
            return name

        extension = create_mcp_extension([MCPServerConfig(
            name="workbench", server=server, enable_skills=False, enable_resources_prompts=False,
        )])
        runtime = AraRuntime(
            Agent(FunctionModel(stream_function=stream)), workspace_dir=tmp_path, enable_workspace=False,
            plugins=PluginRegistry(workspace_dir=tmp_path, builtins=[extension], load_entry_points=False),
        )
        local = InProcessAGUITransport(runtime=runtime)
        asgi_app = create_agui_app(runtime, events_keepalive_seconds=0.05)

        async def take_turn() -> None:
            async for _ in local.stream_run("Hold run open"):
                pass

        async with serve_asgi(asgi_app) as base:
            remote = HttpAGUITransport(f"{base}/ag-ui", thread_id=local.thread_id)
            await remote.sync_metadata()
            local_events, remote_events = [], []
            unsubscribe_local = local.subscribe_events(local_events.append, lambda _: None)
            unsubscribe_remote = remote.subscribe_events(remote_events.append, lambda _: None)
            turn = asyncio.create_task(take_turn())
            try:
                async with asyncio.timeout(5):
                    while local.thread_id not in runtime.active_thread_ids:
                        await asyncio.sleep(0.01)
                    commit = await remote.apply_canvas_template("dashboard", only_if_pristine=True)
                    assert commit is not None
                    assert await remote.apply_canvas_template("dashboard", only_if_pristine=True) is None
                    iid = commit["layout"]["order"][0]
                    await remote.report_canvas_presence(
                        active_page_id="main", focused_instance_id=iid, client_id="peer", client_kind="web",
                    )
                    await remote.patch_surface_data(iid, patch={"/name": "pinned", "/scratch": "temp"})
                    await remote.patch_surface_data(iid, patch={}, deletes=("/scratch",))
                    original = await remote.trigger_surface_action(iid, "tile", "run", source_component_id="run")
                    assert original["code"] == "confirmation_required" and calls == []
                    approved = await remote.trigger_surface_action(
                        iid, "tile", "run", source_component_id="run", confirmed=True,
                        confirmation_token=original["confirmation"]["confirmationToken"],
                    )
                    assert approved["ok"] and calls == ["pinned"]
                    while not any(
                        isinstance(e, CustomEvent) and e.name == CANVAS_ACTIVITY_EVENT_NAME
                        and e.value["phase"] == "completed" for e in remote_events
                    ):
                        await asyncio.sleep(0.01)
                    assert not turn.done()
                    for events in (local_events, remote_events):
                        canvas_events = [e for e in events if isinstance(e, CustomEvent) and e.name in {
                            CANVAS_COMMIT_EVENT_NAME, CANVAS_ACTIVITY_EVENT_NAME, CANVAS_PRESENCE_EVENT_NAME,
                        }]
                        assert [e.value["phase"] for e in canvas_events if e.name == CANVAS_ACTIVITY_EVENT_NAME] == [
                            "running", "completed",
                        ]
                        assert sum(e.name == CANVAS_PRESENCE_EVENT_NAME for e in canvas_events) == 1
                        revisions = [e.value["canvasRev"] for e in canvas_events if e.name == CANVAS_COMMIT_EVENT_NAME]
                        assert len(revisions) >= 3 and revisions == sorted(set(revisions))
            finally:
                release.set()
                await turn
                await unsubscribe_remote()
                await unsubscribe_local()
                await remote.aclose()
        await local.aclose()

    asyncio.run(run())


def test_remote_canvas_journal_delivers_retained_records_after_gap() -> None:
    from ara.core.protocol import JOURNAL_GAP_EVENT_NAME
    from ara.tui.transport.canvas_events import RemoteCanvasJournal

    journal = RemoteCanvasJournal()
    journal.initialize({"lastSeq": 2, "runtimeId": "rt-1"})
    seen: list[CustomEvent] = []
    # Gap followed immediately by retained record seq=5 (<= lastSeq=6) must NOT drop seq=5.
    journal._receive(
        {
            "type": "CUSTOM",
            "name": JOURNAL_GAP_EVENT_NAME,
            "value": {"requestedAfter": 2, "lastSeq": 6, "restarted": False, "runtimeId": "rt-1"},
        },
        seen.append,
    )
    journal._receive(
        {
            "type": "CUSTOM",
            "name": CANVAS_ACTIVITY_EVENT_NAME,
            "seq": 5,
            "value": {"callId": "c1", "phase": "running", "actor": "model", "tool": "srv:t"},
        },
        seen.append,
    )
    assert [e.name for e in seen] == [JOURNAL_GAP_EVENT_NAME, CANVAS_ACTIVITY_EVENT_NAME]
    assert seen[1].value["callId"] == "c1"
