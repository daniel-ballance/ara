"""Canvas-first startup, layout controls, and interrupt visibility."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from conftest import CanvasTestTransport, canvas_projection, canvas_tile, wait_for_ui
from textual.widgets import Static
from typer.testing import CliRunner

import ara.tui.app as tui_app
from ara.cli import app as cli
from ara.core.protocol import ASK_USER_EVENT_NAME, CANVAS_COMMIT_EVENT_NAME
from ara.settings import TuiSettings
from ara.tui.models import InterruptPrompt, InterruptRequestedAction
from ara.tui.transport.protocol import CanvasDefaults
from ara.tui.widgets import ApprovalCard, AskUserCard, Composer


@pytest.mark.parametrize("pristine", [True, False])
def test_canvas_first_startup_uses_conditional_default(tmp_path: Path, pristine: bool) -> None:
    class Transport(CanvasTestTransport):
        canvas_defaults = CanvasDefaults("canvas-first", "dashboard", False)

        def __init__(self) -> None:
            super().__init__()
            self.projection = (
                canvas_projection(revision=0, layout_rev=0)
                if pristine else canvas_projection(canvas_tile("existing"))
            )
            self.applied: list[tuple[str, bool]] = []

        async def apply_canvas_template(self, name: str, *, only_if_pristine: bool = False) -> dict[str, Any]:
            self.applied.append((name, only_if_pristine))
            tile = canvas_tile("dashboard")
            return {
                "threadId": self.thread_id, "canvasRev": 1, "op": "render", "actor": "user",
                "surface": tile, "layout": canvas_projection(tile)["layout"],
            }

    async def run() -> None:
        transport = Transport()
        app = tui_app.AraTuiApp(transport, workspace_dir=tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._canvas_open
            assert app._canvas.follow_agent is False
            assert transport.applied == ([("dashboard", True)] if pristine else [])
            assert set(app._canvas_tile_widgets) == ({"dashboard"} if pristine else {"existing"})
            assert app.query_one(Composer).region.height > 0
    asyncio.run(run())


def test_empty_canvas_first_layout_cycle_and_chat_toggle(tmp_path: Path) -> None:
    async def run() -> None:
        transport = CanvasTestTransport()
        transport.projection = canvas_projection(revision=0, layout_rev=0)
        app = tui_app.AraTuiApp(transport, workspace_dir=tmp_path)
        async with app.run_test(size=(100, 32)) as pilot:
            assert not app._canvas_open
            await pilot.press("ctrl+x", "l")
            await wait_for_ui(pilot, lambda: app._canvas_open)
            assert app._canvas.layout_mode == "canvas-first"
            assert app.query_one("#canvas-empty").region.height > 0
            await pilot.press("escape")
            assert app._canvas_open
            await pilot.press("ctrl+g")
            assert not app._canvas_open
            await pilot.press("ctrl+g")
            assert app._canvas_open
            await app.execute_slash_command("/canvas layout chat-first")
            assert app._canvas.layout_mode == "chat-first" and not app._canvas_open
            await app.execute_slash_command("/canvas layout canvas-first")
            assert app._canvas_open and app.query_one("#canvas-empty").display
            await app.execute_slash_command("/canvas layout auto")
            assert not app._canvas_open
    asyncio.run(run())


def test_approval_and_ask_user_stay_visible_across_canvas_toggle(tmp_path: Path) -> None:
    async def run() -> None:
        transport = CanvasTestTransport()
        app = tui_app.AraTuiApp(transport, workspace_dir=tmp_path, layout="canvas-first")
        async with app.run_test(size=(100, 32)) as pilot:
            await app._apply_actions([InterruptRequestedAction([
                InterruptPrompt(id="approval", reason="Run tool", message="Approval details"),
            ])])
            host = app.query_one("#interrupt-host")
            for expected_card in (ApprovalCard, AskUserCard):
                card = host.query_one(expected_card)
                await pilot.pause()
                assert card.region.height > 0 and app.query_one(Composer).region.height > 0
                await pilot.press("ctrl+g")
                assert not app._canvas_open and card.region.height > 0
                await pilot.press("ctrl+g")
                assert app._canvas_open and card.region.height > 0
                if expected_card is ApprovalCard:
                    transport.emit(ASK_USER_EVENT_NAME, request_id="q", questions=[
                        {"header": "Env", "question": "Which environment?", "options": [{"label": "test"}]},
                    ])
                    await wait_for_ui(pilot, lambda: host.query(AskUserCard))
    asyncio.run(run())


@pytest.mark.parametrize("entry", [[], ["tui"]])
@pytest.mark.parametrize(("flag", "expected"), [("--canvas", "canvas-first"), ("--chat", "chat-first")])
def test_cli_layout_flags(monkeypatch: pytest.MonkeyPatch, entry: list[str], flag: str, expected: str) -> None:
    launched: list[dict[str, Any]] = []
    monkeypatch.setattr(tui_app, "launch_tui", lambda **kwargs: launched.append(kwargs))
    result = CliRunner().invoke(cli, [*entry, flag])
    assert result.exit_code == 0, result.output
    assert launched[0]["layout"] == expected


def test_tui_layout_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARA_TUI_LAYOUT", "canvas-first")
    assert TuiSettings().layout == "canvas-first"


def test_canvas_first_stays_open_after_last_tile_is_dismissed(tmp_path: Path) -> None:
    async def run() -> None:
        transport = CanvasTestTransport(canvas_tile("tile"))
        app = tui_app.AraTuiApp(transport, workspace_dir=tmp_path, layout="canvas-first")
        async with app.run_test() as pilot:
            tile = canvas_tile("tile", revision=2)
            tile["placement"] = "removed"
            transport.emit(
                CANVAS_COMMIT_EVENT_NAME, canvasRev=2, op="dismiss", actor="user",
                layout=canvas_projection()["layout"], surface=tile,
            )
            empty = app.query_one("#canvas-empty", Static)
            await wait_for_ui(pilot, lambda: empty.display)
            assert empty.display and app._canvas_open and app.query_one(Composer).region.height > 0
    asyncio.run(run())
