"""Pilot tests for managed surface actions, pinned approval, and form drafts."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from conftest import CanvasTestTransport, canvas_tile, wait_for_ui
from textual.containers import VerticalScroll
from textual.widgets import Button, Input, Static

from ara.core.protocol import CANVAS_COMMIT_EVENT_NAME
from ara.tui.app import AraTuiApp
from ara.tui.widgets import A2UIActionTriggered, Composer
from ara.tui.widgets.canvas_confirm import CanvasConfirmCard

CHALLENGE = {
    "ok": False, "mode": "mcp_tool", "code": "confirmation_required",
    "confirmation": {
        "tool": "workbench:create_note", "server": "workbench", "destructive": True,
        "trustedTemplate": False, "reason": "The note will be replaced.",
        "args": {"name": "captured", "entries": list(range(42)), "tail": "last argument"},
        "confirmationToken": "captured-token",
        "preview": {"summary": "Overwrite Draft"}, "planDigest": "sha256:pinned",
    },
}


class ActionTransport(CanvasTestTransport):
    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__(canvas_tile("tile"))
        self.result = result
        self.requests: list[tuple[str, Any]] = []

    async def trigger_surface_action(
        self, instance_id: str, surface_id: str, action_id: str, **kwargs: Any,
    ) -> dict[str, Any]:
        self.requests.append(("action", kwargs))
        return {"ok": True, "mode": "mcp_tool", "message": "Note created."} if kwargs["confirmed"] else self.result

    async def patch_surface_data(self, instance_id: str, **kwargs: Any) -> dict[str, Any]:
        self.requests.append(("patch", kwargs))
        return {"ok": True}


async def click_tool(app: AraTuiApp, pilot: Any) -> None:
    tile = app._canvas_tile_widgets["tile"]
    button = next(button for button in tile.query(Button) if str(button.label) == "Run tool")
    button.focus()
    await pilot.press("enter")


@pytest.mark.parametrize("key", ["n", "escape", "enter", "y", "run"])
def test_confirmation_is_visible_and_pinned(tmp_path: Path, key: str) -> None:
    async def run() -> None:
        transport = ActionTransport(CHALLENGE)
        app = AraTuiApp(transport, workspace_dir=tmp_path, layout="canvas-first")
        async with app.run_test(size=(100, 35)) as pilot:
            await click_tool(app, pilot)
            await wait_for_ui(pilot, lambda: app.query(CanvasConfirmCard))
            card = app.query_one(CanvasConfirmCard)
            assert card in app.query_one("#interrupt-host").children and card.region.height > 0
            assert app.focused is card.query_one("#canvas-confirm-cancel")
            assert transport.requests[0][1]["confirmation_token"] is None
            content = " ".join(str(widget.render()) for widget in card.query(Static))
            assert all(text in content for text in (
                "workbench:create_note", "DESTRUCTIVE", "model-authored", "last argument", "41", "Overwrite Draft", "sha256:pinned",
            ))
            if key == "y":
                details = card.query_one(VerticalScroll)
                details.focus()
                await pilot.press("pagedown")
                await wait_for_ui(pilot, lambda: details.scroll_y > 0)
                assert details.scroll_y > 0
                await pilot.press("ctrl+g")
                assert not app._canvas_open and card.region.height > 0
                await pilot.press("ctrl+g")
                assert app._canvas_open and card.region.height > 0
            # The current text can change in the widget without changing the authorized arguments.
            tile_input = app._canvas_tile_widgets["tile"].query_one(Input)
            tile_input.value = "changed after challenge"
            await pilot.pause()
            if key == "run":
                card.query_one("#canvas-confirm-run").focus()
                await pilot.press("enter")
            else:
                await pilot.press(key)
            await wait_for_ui(pilot, lambda: not app.query(CanvasConfirmCard))
            approved = [request for kind, request in transport.requests if kind == "action" and request["confirmed"]]
            if key in ("y", "run"):
                assert len(approved) == 1
                assert approved[0]["confirmation_token"] == "captured-token"
                assert approved[0]["plan_digest"] == "sha256:pinned"
                assert approved[0]["payload"] is None and approved[0]["data_model"] is None
                assert "Note created." in str(app.query_one(".canvas-notice", Static).render())
            else:
                assert approved == []
            assert app._canvas_open and not app.query(CanvasConfirmCard)
    asyncio.run(run())


@pytest.mark.parametrize("transition", ["stale", "removed", "thread"])
def test_confirmation_cancelled_when_surface_can_no_longer_run(tmp_path: Path, transition: str) -> None:
    async def run() -> None:
        transport = ActionTransport(CHALLENGE)
        app = AraTuiApp(transport, workspace_dir=tmp_path, layout="canvas-first")
        async with app.run_test() as pilot:
            await click_tool(app, pilot)
            await wait_for_ui(pilot, lambda: app.query(CanvasConfirmCard))
            if transition == "thread":
                await app.execute_slash_command("/clear")
            else:
                record = canvas_tile("tile", revision=2)
                if transition == "stale":
                    record["stale"] = True
                else:
                    record["placement"] = "removed"
                transport.emit(CANVAS_COMMIT_EVENT_NAME, canvasRev=2, op="update", surface=record)
            await wait_for_ui(pilot, lambda: not app.query(CanvasConfirmCard))
            assert not app.query(CanvasConfirmCard)
            assert app.focused is app.query_one(Composer).editor or isinstance(app.focused, Button)
            assert [kind for kind, _ in transport.requests] == ["action"]
    asyncio.run(run())


@pytest.mark.parametrize("code", ["not_found", "tool_error"])
def test_failed_actions_leave_a_visible_notice(tmp_path: Path, code: str) -> None:
    async def run() -> None:
        transport = ActionTransport({"ok": False, "code": code, "detail": "The selected tile could not run."})
        app = AraTuiApp(transport, workspace_dir=tmp_path, layout="canvas-first")
        async with app.run_test() as pilot:
            await click_tool(app, pilot)
            await wait_for_ui(pilot, lambda: app.query_one(".canvas-notice").display)
            assert "could not run" in str(app.query_one(".canvas-notice", Static).render())
            assert any("could not run" in getattr(item, "text", "") for item in app.state.items)
    asyncio.run(run())


def test_draft_patches_on_blur_and_before_action(tmp_path: Path) -> None:
    async def run() -> None:
        transport = ActionTransport({"ok": True, "mode": "mcp_tool"})
        app = AraTuiApp(transport, workspace_dir=tmp_path, layout="canvas-first")
        async with app.run_test(size=(100, 32)) as pilot:
            field = app._canvas_tile_widgets["tile"].query_one(Input)
            field.focus()
            field.value = "first edit"
            await pilot.pause(0.15)
            assert transport.requests == []
            app.query_one(Composer).editor.focus()
            await wait_for_ui(pilot, lambda: transport.requests)
            assert transport.requests[0][1]["patch"] == {"/name": "first edit"}

            field.focus()
            field.value = "final edit"
            await pilot.pause()
            await click_tool(app, pilot)
            await wait_for_ui(pilot, lambda: len(transport.requests) >= 3)
            assert [kind for kind, _ in transport.requests] == ["patch", "patch", "action"]
            assert transport.requests[1][1]["patch"] == {"/name": "final edit"}
    asyncio.run(run())


def test_slow_action_is_responsive_and_duplicate_clicks_are_ignored(tmp_path: Path) -> None:
    async def run() -> None:
        cancelled = asyncio.Event()

        class SlowTransport(ActionTransport):
            async def trigger_surface_action(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
                self.requests.append(("action", kwargs))
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
                return {"ok": True}

        transport = SlowTransport({})
        app = AraTuiApp(transport, workspace_dir=tmp_path, layout="canvas-first")
        async with app.run_test() as pilot:
            message = {"name": "run", "surface_id": "tile", "instance_id": "tile"}
            app.post_message(A2UIActionTriggered(**message))
            app.post_message(A2UIActionTriggered(**message))
            await wait_for_ui(pilot, lambda: transport.requests)
            await pilot.press("escape")
            await asyncio.wait_for(cancelled.wait(), timeout=1)
            assert len(transport.requests) == 1 and app._canvas_open
    asyncio.run(run())


def test_pending_draft_survives_refresh_and_page_switch(tmp_path: Path) -> None:
    async def run() -> None:
        entered, release = asyncio.Event(), asyncio.Event()

        class Transport(ActionTransport):
            async def patch_surface_data(self, instance_id: str, **kwargs: Any) -> dict[str, Any]:
                entered.set()
                await release.wait()
                return await super().patch_surface_data(instance_id, **kwargs)

        transport = Transport({"ok": True})
        app = AraTuiApp(transport, workspace_dir=tmp_path, layout="canvas-first")
        async with app.run_test() as pilot:
            try:
                field = app._canvas_tile_widgets["tile"].query_one(Input)
                field.focus()
                field.value = "my draft"
                await pilot.pause()
                newer = canvas_tile("tile", revision=2)
                newer["payload"]["dataModel"]["name"] = "agent update"
                transport.emit(CANVAS_COMMIT_EVENT_NAME, canvasRev=2, op="update", actor="model", surface=newer)
                await wait_for_ui(pilot, lambda: app.state.canvas_rev == 2)
                assert app._canvas_tile_widgets["tile"].query_one(Input).value == "my draft"
                await app.execute_slash_command("/canvas page other")
                await asyncio.wait_for(entered.wait(), timeout=2)
                await app.execute_slash_command("/canvas page main")
                assert app._canvas_tile_widgets["tile"].query_one(Input).value == "my draft"
            finally:
                release.set()
            await wait_for_ui(pilot, lambda: transport.requests)
            assert transport.requests[0][1]["patch"] == {"/name": "my draft"}
    asyncio.run(run())
