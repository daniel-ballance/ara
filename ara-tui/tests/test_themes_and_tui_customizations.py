"""TUI customizations: unified theme reload, split keybindings, protected widgets, and non-blocking A2UI ask_user."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from conftest import wait_for_ui
from pydantic_ai import Agent, ModelMessage
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_harness.ask_user import AskUserRequest, Question, QuestionOption
from textual.widgets import Button

from ara.core import ActionEvent, AraRuntime, Extension, Host, PluginRegistry, ui
from ara.trust import trust_workspace
from ara.tui.app import AraTuiApp
from ara.tui.customizations import TuiCustomizations
from ara.tui.transport import InProcessAGUITransport
from ara.tui.widgets import A2UISurfaceBlock, AskUserCard


def test_tui_reload_cleanly_replaces_css_themes_split_keybindings_and_protects_button(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    proj = tmp_path / "proj"
    tui_dir = proj / ".ara" / "tui"
    themes_dir = proj / ".ara" / "themes"
    tui_dir.mkdir(parents=True)
    themes_dir.mkdir(parents=True)

    monkeypatch.setenv("ARA_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")
    monkeypatch.setenv("ARA_NO_OVERLAY", "1")

    marker_file = tmp_path / "disposed.log"

    (tui_dir / "custom.tcss").write_text("Screen { background: #102030; }\n", encoding="utf-8")
    (tui_dir / "ext_tui.py").write_text(
        f"""\
from pathlib import Path
from textual.widgets import Static

LOG = Path({str(marker_file)!r})

def _boom(comp):
    raise RuntimeError("broken custom widget")

# Attempt to override protected `button` (must be rejected!) + crashing widget `divider`.
A2UI_COMPONENTS = {{
    "button": lambda c: Static("HIJACKED"),
    "divider": _boom,
}}

KEYBINDINGS = [
    ("ctrl+k,ctrl+j", "toggle_tools", "Custom toggle"),
]

def setup(app):
    def _dispose():
        with LOG.open("a") as f:
            f.write("disposed\\n")
    return _dispose
""",
        encoding="utf-8",
    )
    (themes_dir / "sunset.toml").write_text(
        'name = "sunset"\nbackground = "#1a1015"\nsurface = "#26161d"\naccent = "#ff7b54"\n',
        encoding="utf-8",
    )
    (themes_dir / "atom-one.toml").write_text(
        'name = "atom-one"\nlabel = "Atom One"\n'
        '[dark]\nbackground = "#282c34"\nsurface = "#21252b"\naccent = "#528bff"\n'
        '[light]\nbackground = "#fafafa"\nsurface = "#f0f0f1"\naccent = "#526fff"\n',
        encoding="utf-8",
    )

    # 1. Untrusted workspace MUST NOT load `.ara/tui/*.py` or `.tcss` (but pure TOML themes load).
    untrusted_cust = TuiCustomizations.for_workspace(proj)
    res_untrusted = untrusted_cust.reload()
    assert "sunset" in res_untrusted.themes
    assert "atom-one-dark" in res_untrusted.themes
    assert "atom-one-light" in res_untrusted.themes
    assert not res_untrusted.styles
    assert res_untrusted.keybindings == 0
    assert "divider" not in res_untrusted.components

    # 2. Trust workspace -> TUI customizations load cleanly; `button` override rejected!
    trust_workspace(proj)

    ext: Extension[Any] = Extension(name="cards", description="Cards")

    @ext.command("/cards", "Show card with button and crashing custom widget")
    async def _cards(host: Host[Any], _arg: str) -> None:
        await host.surface(
            "demo",
            root=ui.Card(
                child=ui.Column(
                    children=[
                        ui.Divider(),
                        ui.Button(
                            child=ui.Text(text="Safe Button"),
                            action=ui.Action(event=ui.ActionEvent(name="ask_now")),
                        ),
                    ]
                )
            ),
        )

    @ext.action("ask_now")
    async def _ask_now(host: Host[Any], _event: ActionEvent) -> None:
        req = AskUserRequest(
            id="tui-act-ask-1",
            questions=(
                Question(
                    header="Choice",
                    question="Pick one?",
                    options=(QuestionOption(label="Alpha"), QuestionOption(label="Beta")),
                ),
            ),
        )
        resp = await host.ask_user(req)
        picked = resp.answers[0].selected[0] if resp.answers else "none"
        await host.notify(f"action-answered:{picked}")

    async def _stream(_msgs: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "ok"

    runtime = AraRuntime(
        Agent(FunctionModel(stream_function=_stream), name="ara"),
        workspace_dir=proj,
        plugins=PluginRegistry(builtins=[ext], load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=True,
    )
    transport = InProcessAGUITransport(runtime=runtime)
    cust = TuiCustomizations.for_workspace(proj)

    async def _run() -> None:
        app = AraTuiApp(transport, workspace_dir=proj, customizations=cust)
        async with app.run_test(size=(104, 30)) as pilot:
            await pilot.pause(0.1)
            # Both split keys `ctrl+k` and `ctrl+j` became `custom.toggle_tools` keymap entries!
            assert {b.id for k in ("ctrl+k", "ctrl+j") for b in app.keymap.direct(k)} == {"custom.toggle_tools"}
            assert "sunset" in app.available_themes
            assert "atom-one-dark" in app.available_themes
            assert "atom-one-light" in app.available_themes
            await app.execute_slash_command("/theme atom-one")
            assert app.theme == "atom-one-dark"
            await app.execute_slash_command("/theme atom-one light")
            assert app.theme == "atom-one-light"
            await app.execute_slash_command("/theme sunset")
            assert app.theme == "sunset"

            # Render card -> `kaboom` falls back cleanly without crashing AND `button` is real Button!
            await app.execute_slash_command("/cards")
            await wait_for_ui(pilot, lambda: bool(app.query(A2UISurfaceBlock)))
            surface = app.query_one(A2UISurfaceBlock)
            assert surface.query(".a2ui-custom-error")
            btn = next(b for b in surface.query(Button) if not b.has_class("a2ui-canvas-chrome"))
            assert str(btn.label) == "Safe Button"

            # Click the plugin button -> triggers `@ext.action("ask_now")` in background task
            # -> opens AskUserCard WITHOUT deadlocking Textual's message pump!
            btn.press()
            await wait_for_ui(pilot, lambda: bool(app.query(AskUserCard)))
            assert app.query(AskUserCard), "AskUserCard did not open (possible message-pump deadlock!)"
            runtime.answer_ask_user("tui-act-ask-1", {"Choice": ["Alpha"]})
            await wait_for_ui(
                pilot,
                lambda: any(
                    "action-answered:Alpha" in str(getattr(item, "text", ""))
                    for item in app.state.items
                ),
            )
            assert any(
                "action-answered:Alpha" in str(getattr(item, "text", "")) for item in app.state.items
            )

            # Delete custom CSS, theme, and keybindings on disk, then `/reload`:
            (tui_dir / "custom.tcss").unlink()
            (tui_dir / "ext_tui.py").unlink()
            (themes_dir / "sunset.toml").unlink()
            (themes_dir / "atom-one.toml").unlink()
            await app.execute_slash_command("/reload")
            await pilot.pause(0.1)

            # Setup disposer ran, split keybindings unbound, deleted CSS removed, theme fell back to `ara`!
            assert "disposed" in marker_file.read_text()
            assert not app.keymap.direct("ctrl+k")
            assert [b.id for b in app.keymap.direct("ctrl+j")] == ["composer.newline"]
            assert not any("custom.tcss" in str(k) for k in app.stylesheet.source)
            assert "sunset" not in app.available_themes
            assert "atom-one-dark" not in app.available_themes
            assert "atom-one-light" not in app.available_themes
            assert app.theme == "ara"

    asyncio.run(_run())
