"""End-to-end offline tests for `ara-core` plugins, prompt templates, TUI customizations, and `ara serve`."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from ara.core import AraRuntime, PluginRegistry, StatusChip
from ara.core.server import create_agui_app
from ara.tui.app import AraTuiApp
from ara.tui.customizations import TuiCustomizations
from ara.tui.models import A2UISurfaceItem
from ara.tui.state import TranscriptState
from ara.tui.transport import HttpAGUITransport, InProcessAGUITransport
from ara.tui.widgets import A2UISurfaceBlock, StatusFooter


def test_a2ui_capability_emits_snapshot_and_patch_through_agui(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")
    agent: Agent[None, str] = Agent()

    async def stream_fn(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        tool_returns = [
            part
            for msg in messages
            for part in msg.parts
            if getattr(part, "part_kind", None) == "tool-return"
        ]
        if len(tool_returns) == 0:
            args = json.dumps(
                {
                    "surface_id": "build-1",
                    "target": "canvas",
                    "title": "Build Pipeline",
                    "components": [
                        {"id": "title", "component": "Text", "text": {"@path": "/title"}},
                        {"id": "prog", "component": "Slider", "label": "steps", "min": 0, "max": 2, "value": {"@path": "/step"}},
                        {"id": "root", "component": "Column", "children": ["title", "prog"]},
                    ],
                    "data_model": {"title": "Build Pipeline", "step": 1},
                }
            )
            yield {0: DeltaToolCall(name="render_surface", json_args=args, tool_call_id="tc1")}
            return
        if len(tool_returns) == 1:
            update_args = json.dumps(
                {
                    "surface_id": "build-1",
                    "expected_content_rev": 1,
                    "title": "Build Complete",
                    "data_model_path": "/",
                    "data_model_value": {"title": "Build Complete", "step": 2},
                }
            )
            yield {0: DeltaToolCall(name="update_surface", json_args=update_args, tool_call_id="tc2")}
            return
        yield "Pipeline finished."

    runtime = AraRuntime(
        agent,
        model=FunctionModel(stream_function=stream_fn),
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=True,
    )
    transport = InProcessAGUITransport(runtime=runtime)
    state = TranscriptState()
    state.active_thread_id = transport.thread_id

    async def _run() -> None:
        async for ev in transport.stream_run("Run pipeline"):
            state.apply(ev)
        tiles = state.canvas_tiles()
        assert len(tiles) == 1
        surf = tiles[0]
        assert isinstance(surf, A2UISurfaceItem)
        assert surf.surface_id == "build-1"
        assert surf.instance_id == surf.id
        assert surf.title == "Build Complete"
        assert len(surf.operations) == 1
        assert surf.operations[0]["version"] == "1.0"
        assert surf.operations[0]["createSurface"]["dataModel"] == {"title": "Build Complete", "step": 2}
        assert state.last_assistant_text == "Pipeline finished."
        await transport.aclose()

    asyncio.run(_run())


def test_core_plugins_prompts_and_separate_tui_customizations_hot_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")
    plugins_dir = tmp_path / ".ara" / "plugins"
    prompts_dir = tmp_path / ".ara" / "prompts"
    tui_dir = tmp_path / ".ara" / "tui"
    themes_dir = tui_dir / "themes"
    for d in (plugins_dir, prompts_dir, themes_dir):
        d.mkdir(parents=True)

    # 1. Pure UI-free core plugin (no Textual/Rich imports at all!)
    plugin_file = plugins_dir / "checks.py"
    plugin_file.write_text(
        """\
from ara.core import Extension, Host, StatusChip, ui

ext = Extension(description="UI-free workspace checks plugin")

@ext.lifespan
async def _life(host: Host):
    yield {"chip": StatusChip(id="checks", label="checks:v1", tone="muted")}

@ext.status
def _status(host: Host) -> list[StatusChip]:
    chip = (host.state or {}).get("chip") or StatusChip(id="checks", label="checks:v1", tone="muted")
    return [chip]

@ext.command("/checks", "Render checks card")
async def run_checks(host: Host, arg: str) -> None:
    if isinstance(host.state, dict):
        host.state["chip"] = StatusChip(id="checks", label="checks:ok", tone="success")
    await host.surface(
        "checks-card",
        root=ui.Card(
            child=ui.Column(
                children=[
                    ui.Text(text="### Checks v1"),
                    ui.Slider(label="tests", min=0, max=3, value=3),
                    ui.Icon(name="check"),
                ]
            )
        ),
    )
    await host.refresh_status()
""",
        encoding="utf-8",
    )

    # 2. Zero-code prompt template
    (prompts_dir / "review.md").write_text(
        "---\ndescription: Quick review\n---\nReview this: {{args}}\n",
        encoding="utf-8",
    )

    # 3. Separate TUI-only customizations (custom A2UI widget + TOML theme)
    (tui_dir / "widgets.py").write_text(
        """\
from rich.text import Text
from textual.widgets import Static

A2UI_COMPONENTS = {
    "icon": lambda c: Static(Text(f"custom-icon:{c.get('name')}")),
}
""",
        encoding="utf-8",
    )
    (themes_dir / "midnight.toml").write_text(
        'name = "midnight"\nbackground = "#090b10"\nsurface = "#12151f"\naccent = "#7aa2f7"\n',
        encoding="utf-8",
    )

    seen_prompts: list[str] = []
    agent: Agent[None, str] = Agent()

    async def stream_fn(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        for msg in messages:
            for part in msg.parts:
                if getattr(part, "part_kind", None) == "user-prompt":
                    seen_prompts.append(str(part.content))
        yield "Reviewed!"

    registry = PluginRegistry(
        plugin_dirs=[plugins_dir],
        prompt_dirs=[prompts_dir],
        load_entry_points=False,
    )
    runtime = AraRuntime(
        agent,
        model=FunctionModel(stream_function=stream_fn),
        workspace_dir=tmp_path,
        plugins=registry,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=True,
    )
    transport = InProcessAGUITransport(runtime=runtime)
    customizations = TuiCustomizations(tui_dirs=[tui_dir])

    async def _run() -> None:
        app = AraTuiApp(transport, workspace_dir=tmp_path, customizations=customizations)
        async with app.run_test(size=(104, 28)) as pilot:
            await pilot.pause(0.05)
            footer = app.query_one(StatusFooter)
            assert footer.status_chips == (StatusChip(id="checks", label="checks:v1", tone="muted"),)
            assert "midnight" in app.available_themes

            await app.execute_slash_command("/theme midnight")
            assert app.theme == "midnight"

            await app.execute_slash_command("/checks")
            for _ in range(40):
                if app.query(A2UISurfaceBlock):
                    break
                await pilot.pause(0.05)
            assert footer.status_chips == (StatusChip(id="checks", label="checks:ok", tone="success"),)
            assert "Checks v1" in str(app.query_one(A2UISurfaceBlock)._item.operations)

            # Prompt template `/review` expands {{args}} and runs through ara-core.
            await app.execute_slash_command("/review src/ara/cli.py")
            for _ in range(40):
                if app.state.last_assistant_text == "Reviewed!":
                    break
                await pilot.pause(0.05)
            assert any("Review this: src/ara/cli.py" in p for p in seen_prompts)
            assert app.state.last_assistant_text == "Reviewed!"

            # Edit core plugin on disk and hot-reload in the same session!
            plugin_file.write_text(
                plugin_file.read_text(encoding="utf-8")
                .replace("checks:v1", "checks:v2")
                .replace("Checks v1", "Checks v2"),
                encoding="utf-8",
            )
            await app.execute_slash_command("/reload")
            await pilot.pause(0.05)
            assert footer.status_chips == (StatusChip(id="checks", label="checks:v2", tone="muted"),)

            await app.execute_slash_command("/checks")
            for _ in range(40):
                if "Checks v2" in str(app.query_one(A2UISurfaceBlock)._item.operations):
                    break
                await pilot.pause(0.05)
            assert "Checks v2" in str(app.query_one(A2UISurfaceBlock)._item.operations)

    asyncio.run(_run())


def test_http_client_talks_to_ara_serve_agui_app_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `HttpAGUITransport` + `AraTuiApp` talking to `create_agui_app(AraRuntime)` over ASGI."""
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")
    plugins_dir = tmp_path / ".ara" / "plugins"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "ping.py").write_text(
        """\
from ara.core import Extension, Host, StatusChip, ui

ext = Extension(description="Ping plugin")

@ext.status
def _status(host: Host) -> list[StatusChip]:
    return [StatusChip(id="srv", label="srv:up", tone="success")]

@ext.command("/ping", "Emit live pong surface")
async def ping(host: Host, arg: str) -> None:
    await host.surface(
        "pong-1",
        root=ui.Card(
            child=ui.Column(
                children=[
                    ui.Text(text="### Pong from ara serve"),
                    ui.Text(text=arg or "ok"),
                ]
            )
        ),
    )
""",
        encoding="utf-8",
    )

    agent: Agent[None, str] = Agent()

    async def stream_fn(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        yield "Hello over AG-UI HTTP!"

    runtime = AraRuntime(
        agent,
        model=FunctionModel(stream_function=stream_fn),
        workspace_dir=tmp_path,
        plugins=PluginRegistry(plugin_dirs=[plugins_dir], load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=True,
    )
    asgi_app = create_agui_app(runtime)

    async def _run() -> None:
        client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=asgi_app),
            base_url="http://ara.local",
        )
        transport = HttpAGUITransport("http://ara.local/ag-ui", client=client)
        app = AraTuiApp(transport, workspace_dir=tmp_path, customizations=TuiCustomizations())
        async with app.run_test(size=(104, 24)) as pilot:
            await pilot.pause(0.1)
            footer = app.query_one(StatusFooter)
            assert footer.status_chips == (StatusChip(id="srv", label="srv:up", tone="success"),)

            # Remote core plugin command streams A2UI surface over HTTP SSE!
            await app.execute_slash_command("/ping hi")
            for _ in range(40):
                if app.query(A2UISurfaceBlock):
                    break
                await pilot.pause(0.05)
            assert "Pong from ara serve" in str(app.query_one(A2UISurfaceBlock)._item.operations)

            # Regular prompt runs through POST /ag-ui SSE!
            await app._submit_user_input("Say hi")
            for _ in range(40):
                if app.state.last_assistant_text == "Hello over AG-UI HTTP!":
                    break
                await pilot.pause(0.05)
            assert app.state.last_assistant_text == "Hello over AG-UI HTTP!"

        await client.aclose()

    asyncio.run(_run())
