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
                    "title": "Build Pipeline",
                    "components": [
                        {"type": "progress", "label": "steps", "value": 1, "total": 2},
                    ],
                }
            )
            yield {0: DeltaToolCall(name="render_surface", json_args=args, tool_call_id="tc1")}
            return
        if len(tool_returns) == 1:
            patch_args = json.dumps(
                {
                    "surface_id": "build-1",
                    "patch": [
                        {"op": "replace", "path": "/title", "value": "Build Complete"},
                        {"op": "replace", "path": "/components/0/value", "value": 2},
                    ],
                }
            )
            yield {0: DeltaToolCall(name="patch_surface", json_args=patch_args, tool_call_id="tc2")}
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

    async def _run() -> None:
        async for ev in transport.stream_run("Run pipeline"):
            state.apply(ev)
        surf = state.get_item("build-1")
        assert isinstance(surf, A2UISurfaceItem)
        assert surf.title == "Build Complete"
        assert surf.components[0]["value"] == 2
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
from ara.core import AraPlugin, PluginContext, SlashCommand, StatusChip

class ChecksPlugin(AraPlugin):
    name = "checks"
    description = "UI-free workspace checks plugin"

    def __init__(self) -> None:
        self._chip = StatusChip(id="checks", label="checks:v1", tone="muted")

    def commands(self) -> list[SlashCommand]:
        return [SlashCommand("/checks", "Render checks card", self.run_checks)]

    def status_chips(self) -> list[StatusChip]:
        return [self._chip]

    async def run_checks(self, ctx: PluginContext, arg: str) -> None:
        self._chip = StatusChip(id="checks", label="checks:ok", tone="success")
        await ctx.emit_surface(
            "checks-card",
            title="Checks v1",
            components=[
                {"type": "progress", "label": "tests", "value": 3, "total": 3},
                {"type": "sparkline", "values": [1, 2, 3]},
            ],
        )
        await ctx.publish_status()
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
    "sparkline": lambda c: Static(Text(f"spark:{c.get('values')}")),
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
            await pilot.pause(0.1)
            assert footer.status_chips == (StatusChip(id="checks", label="checks:ok", tone="success"),)
            assert app.query_one(A2UISurfaceBlock)._item.title == "Checks v1"

            # Prompt template `/review` expands {{args}} and runs through ara-core.
            await app.execute_slash_command("/review src/ara/cli.py")
            await pilot.pause(0.1)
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
            await pilot.pause(0.1)
            assert app.query_one(A2UISurfaceBlock)._item.title == "Checks v2"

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
from ara.core import AraPlugin, PluginContext, SlashCommand, StatusChip

class PingPlugin(AraPlugin):
    name = "ping"

    def commands(self) -> list[SlashCommand]:
        return [SlashCommand("/ping", "Emit live pong surface", self.ping)]

    def status_chips(self) -> list[StatusChip]:
        return [StatusChip(id="srv", label="srv:up", tone="success")]

    async def ping(self, ctx: PluginContext, arg: str) -> None:
        await ctx.emit_surface("pong-1", title="Pong from ara serve", components=[{"type": "text", "text": arg or "ok"}])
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
            await pilot.pause(0.1)
            assert app.query_one(A2UISurfaceBlock)._item.title == "Pong from ara serve"

            # Regular prompt runs through POST /ag-ui SSE!
            await app._submit_user_input("Say hi")
            for _ in range(40):
                if app.state.last_assistant_text == "Hello over AG-UI HTTP!":
                    break
                await pilot.pause(0.05)
            assert app.state.last_assistant_text == "Hello over AG-UI HTTP!"

        await client.aclose()

    asyncio.run(_run())
