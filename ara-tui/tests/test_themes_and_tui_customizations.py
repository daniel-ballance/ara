"""Tests for Slice 3: unified themes, TUI customizations, reload replacement, and non-blocking A2UI ask_user."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_harness.ask_user import AskUserRequest, Question, QuestionOption
from textual.widgets import Button

from ara.core import ActionEvent, AraRuntime, Extension, Host, PluginRegistry, ui
from ara.themes import AraTheme, discover_themes, load_theme_file
from ara.trust import trust_workspace
from ara.tui.app import AraTuiApp
from ara.tui.customizations import TuiCustomizations
from ara.tui.transport import InProcessAGUITransport
from ara.tui.widgets import A2UISurfaceBlock, AskUserCard


def test_theme_validation_rejects_css_injection_and_builtin_shadowing(tmp_path: Path) -> None:
    themes_dir = tmp_path / ".ara" / "themes"
    themes_dir.mkdir(parents=True)

    # 1. Valid single-mode theme compiles cleanly to Web CSS and Textual kwargs.
    valid = themes_dir / "nord-frost.toml"
    valid.write_text(
        'name = "nord-frost"\nlabel = "Nord Frost"\ndark = true\n'
        'background = "#2e3440"\nsurface = "#3b4252"\nforeground = "#eceff4"\naccent = "#88c0d0"\n',
        encoding="utf-8",
    )
    t = load_theme_file(valid, source="workspace")
    assert not t.is_dual_mode
    assert t.supported_modes == ("dark",)
    css = t.to_web_css()
    assert "@layer presets" in css
    assert ":root[data-preset='nord-frost']" in css
    assert "color-scheme: dark;" in css
    assert "--canvas: #2e3440;" in css
    assert t.to_textual_kwargs()["background"] == "#2e3440"
    assert [v["name"] for v in t.to_textual_variants()] == ["nord-frost"]

    # 1b. Dual-mode theme (`[dark]` + `[light]`) compiles to CSS `light-dark(...)` and two Textual variants.
    dual = themes_dir / "atom-one.toml"
    dual.write_text(
        'name = "atom-one"\nlabel = "Atom One"\n\n'
        '[dark]\nbackground = "#282c34"\nsurface = "#21252b"\nforeground = "#abb2bf"\naccent = "#528bff"\n\n'
        '[light]\nbackground = "#fafafa"\nsurface = "#f0f0f1"\nforeground = "#383a42"\naccent = "#526fff"\n',
        encoding="utf-8",
    )
    td = load_theme_file(dual, source="workspace")
    assert td.is_dual_mode
    assert td.supported_modes == ("light", "dark")
    dual_css = td.to_web_css()
    assert "color-scheme:" not in dual_css
    assert "--canvas: light-dark(#fafafa, #282c34);" in dual_css
    assert "--accent: light-dark(#526fff, #528bff);" in dual_css
    dual_meta = td.to_web_metadata()
    assert dual_meta["modes"] == ["light", "dark"]
    assert dual_meta["seeds"]["--canvas"] == "light-dark(#fafafa, #282c34)"
    variants = td.to_textual_variants()
    assert [(v["name"], v["dark"], v["background"]) for v in variants] == [
        ("atom-one-dark", True, "#282c34"),
        ("atom-one-light", False, "#fafafa"),
    ]

    # 1c. Invalid dual-mode injection inside `[light]` MUST be rejected.
    evil_dual = themes_dir / "evil-dual.toml"
    evil_dual.write_text(
        'name = "evil-dual"\n[dark]\nbackground = "#111111"\n[light]\nbackground = "#fff; } body { color: red }"\n',
        encoding="utf-8",
    )
    with pytest.raises(Exception):
        load_theme_file(evil_dual)

    # 2. CSS injection in color value MUST be rejected.
    inject_color = themes_dir / "evil-color.toml"
    inject_color.write_text(
        'name = "evil-color"\nbackground = "#000; } body { background: red }"\n',
        encoding="utf-8",
    )
    with pytest.raises(Exception):
        load_theme_file(inject_color)

    # 3. CSS injection in slug MUST be rejected.
    inject_slug = themes_dir / "evil-slug.toml"
    inject_slug.write_text(
        'name = "bad\']{color:red}"\nbackground = "#112233"\n',
        encoding="utf-8",
    )
    with pytest.raises(Exception):
        load_theme_file(inject_slug)

    # 4. Built-in theme shadowing (`ara`, `t3-slate`, `omarchy`, `paper`) MUST be rejected.
    for reserved in ("ara", "t3-slate", "omarchy", "paper"):
        p = themes_dir / f"{reserved}.toml"
        p.write_text(f'name = "{reserved}"\nbackground = "#000000"\n', encoding="utf-8")

    found, errs = discover_themes(tmp_path, include_packages=False)
    assert "nord-frost" in found
    assert not (set(found) & {"ara", "t3-slate", "omarchy", "paper", "evil-color"})
    assert len(errs) >= 6


def test_tui_customizations_does_not_import_pydantic_ai(tmp_path: Path) -> None:
    """Verify remote `--url` TUI customization loading never pulls `pydantic_ai`."""
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from ara.tui.customizations import TuiCustomizations\n"
        f"c = TuiCustomizations.for_workspace(Path({str(tmp_path)!r}))\n"
        "c.reload()\n"
        "assert 'pydantic_ai' not in sys.modules, 'pydantic_ai was eagerly imported!'\n"
        "print('OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "OK" in proc.stdout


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

    disposed: list[str] = []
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
            # Both split keys `ctrl+k` and `ctrl+j` were bound!
            k2b = app._bindings.key_to_bindings
            assert "ctrl+k" in k2b and "ctrl+j" in k2b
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
            for _ in range(30):
                if app.query(A2UISurfaceBlock):
                    break
                await pilot.pause(0.05)
            surface = app.query_one(A2UISurfaceBlock)
            assert surface.query(".a2ui-custom-error")
            btn = next(b for b in surface.query(Button) if not b.has_class("a2ui-canvas-chrome"))
            assert str(btn.label) == "Safe Button"

            # Click the plugin button -> triggers `@ext.action("ask_now")` in background task
            # -> opens AskUserCard WITHOUT deadlocking Textual's message pump!
            btn.press()
            for _ in range(40):
                if app.query(AskUserCard):
                    break
                await pilot.pause(0.05)
            assert app.query(AskUserCard), "AskUserCard did not open (possible message-pump deadlock!)"
            runtime.answer_ask_user("tui-act-ask-1", {"Choice": ["Alpha"]})
            for _ in range(40):
                if any("action-answered:Alpha" in str(getattr(item, "text", "")) for item in app.state.items):
                    break
                await pilot.pause(0.05)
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
            assert "ctrl+k" not in app._bindings.key_to_bindings
            assert "ctrl+j" not in app._bindings.key_to_bindings
            assert not any("custom.tcss" in str(k) for k in app.stylesheet.source)
            assert "sunset" not in app.available_themes
            assert "atom-one-dark" not in app.available_themes
            assert "atom-one-light" not in app.available_themes
            assert app.theme == "ara"

    asyncio.run(_run())
