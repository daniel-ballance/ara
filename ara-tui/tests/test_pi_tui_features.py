"""Tests for Pi TUI power features: paste folding, Shift+Tab, Up-recall, !cmd/!!cmd, /export."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_harness.permissions import PermissionMode
from textual import events

from ara.core.sessions import SessionStore
from ara.tui.app import AraTuiApp
from ara.tui.transport import InProcessAGUITransport
from ara.tui.widgets.composer import Composer, PromptSubmitted


def _make_app(
    tmp_path: Path,
    *,
    permission_mode: PermissionMode = "auto",
    gate: asyncio.Event | None = None,
    started: asyncio.Event | None = None,
) -> tuple[AraTuiApp, list[str]]:
    seen_prompts: list[str] = []

    async def _stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        from pydantic_ai.messages import ModelRequest, UserPromptPart

        for m in reversed(messages):
            if isinstance(m, ModelRequest):
                for p in m.parts:
                    if isinstance(p, UserPromptPart) and isinstance(p.content, str):
                        seen_prompts.append(p.content)
                        break
                break
        if started is not None:
            started.set()
        if gate is not None:
            await gate.wait()
        yield "ok"

    agent: Agent[None, str] = Agent(FunctionModel(stream_function=_stream), name="tui-pi-test")
    transport = InProcessAGUITransport(
        agent,
        workspace_dir=tmp_path,
        permission_mode=permission_mode,
        session_store=SessionStore(tmp_path / "sessions"),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=False,
    )
    app = AraTuiApp(transport, workspace_dir=tmp_path, permission_mode=permission_mode)
    return app, seen_prompts


@pytest.mark.anyio
async def test_paste_folding_and_expand(tmp_path: Path) -> None:
    app, _ = _make_app(tmp_path)
    async with app.run_test() as pilot:
        editor = app.query_one(Composer).editor
        editor.insert("Check: ")
        big = "\n".join(f"line {i}" for i in range(15))
        # First paste folds into a compact marker
        await editor._on_paste(events.Paste(big))
        await pilot.pause()
        assert editor.text == "Check: [Pasted #1 +15 lines]"
        assert editor.expand_text() == f"Check: {big}"

        # Pasting the same payload a second time unfolds it in place in the text field
        await editor._on_paste(events.Paste(big))
        await pilot.pause()
        assert editor.text == f"Check: {big}"
        assert "[Pasted #" not in editor.text
        assert editor.expand_text() == f"Check: {big}"


@pytest.mark.anyio
async def test_shift_tab_cycles_effort_and_up_recalls_queue(tmp_path: Path) -> None:
    gate = asyncio.Event()
    started = asyncio.Event()
    app, _ = _make_app(tmp_path, gate=gate, started=started)
    async with app.run_test() as pilot:
        assert app.transport.reasoning_effort is None
        await pilot.press("shift+tab")
        await pilot.pause()
        assert app.transport.reasoning_effort == "none"
        await pilot.press("shift+tab")
        await pilot.pause()
        assert app.transport.reasoning_effort == "low"

        # Submit a real turn, queue a real follow-up while busy, then recall via Up on the empty composer.
        await app.on_prompt_submitted(PromptSubmitted("first turn"))
        await asyncio.wait_for(started.wait(), 2.0)
        await app.on_prompt_submitted(PromptSubmitted("queued follow-up prompt", mode="followUp"))
        assert len(app._queued_prompts) == 1

        await pilot.press("up")
        await pilot.pause()
        assert len(app._queued_prompts) == 0
        assert "queued follow-up prompt" in app.query_one(Composer).editor.text

        gate.set()
        if app._active_run_task is not None:
            await asyncio.wait_for(app._active_run_task, 2.0)


@pytest.mark.anyio
async def test_inline_shell_escape_and_read_only_guard(tmp_path: Path) -> None:
    # 1. Read-only mode blocks !cmd and !!cmd
    ro_app, _ = _make_app(tmp_path, permission_mode="read-only")
    async with ro_app.run_test():
        await ro_app._submit_user_input("!echo should-not-run")
        assert ro_app._pending_shell_context == []

    # 2. Auto mode: !!cmd is display-only, !cmd injects into next turn context
    app, seen = _make_app(tmp_path, permission_mode="auto")
    async with app.run_test() as pilot:
        await app._submit_user_input("!!echo display-only")
        assert app._inline_shell_task is not None
        await app._inline_shell_task
        assert app._pending_shell_context == []

        await app._submit_user_input("!echo hello-from-shell")
        assert app._inline_shell_task is not None
        await app._inline_shell_task
        assert len(app._pending_shell_context) == 1
        assert "hello-from-shell" in app._pending_shell_context[0]

        await app._submit_user_input("Explain that output")
        if app._active_run_task is not None:
            await app._active_run_task
        await pilot.pause()
        assert len(seen) == 1
        assert "hello-from-shell" in seen[0]
        assert "Explain that output" in seen[0]

        # Test /export writes HTML file
        out_file = tmp_path / "transcript.html"
        await app.execute_slash_command(f"/export {out_file}")
        assert out_file.is_file()
        assert "Explain that output" in out_file.read_text(encoding="utf-8")
