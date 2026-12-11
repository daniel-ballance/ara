"""Physical-key Pilot tests for the declarative TUI keymap, `Ctrl+X` leader chords, and layered Escape."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import BaseEvent, CustomEvent, RunFinishedEvent, RunFinishedSuccessOutcome, RunStartedEvent
from conftest import FakeAGUITransport, wait_for_ui
from textual.command import CommandPalette
from textual.widgets import Static

from ara.core.attachments import UserMessageContent
from ara.core.protocol import ASK_USER_EVENT_NAME
from ara.tui import keymap_commands
from ara.tui.app import AraTuiApp
from ara.tui.clipboard import ClipboardAttachment
from ara.tui.keymap import build_keymap, detect_tmux_root_conflicts, normalize_key, tmux_key_to_textual
from ara.tui.models import InterruptDecision
from ara.tui.widgets import ActivityBar, AskUserCard, Composer, SuggestionPopup
from ara.tui.widgets.canvas_header import CanvasPageTab

# Real `tmux list-keys -T root` output from Omarchy's default `~/.config/tmux/tmux.conf`.
OMARCHY_ROOT_KEYS = """\
bind-key    -T root M-Enter   split-window -h -c "#{pane_current_path}"
bind-key    -T root M-Escape  copy-mode
bind-key -r -T root M-Up      select-pane -U
bind-key -r -T root M-Down    select-pane -D
bind-key -r -T root M-Left    select-window -p
bind-key -r -T root M-Right   select-window -n
bind-key    -T root M-1       select-window -t :=1
bind-key    -T root M-9       select-window -t :=9
bind-key    -T root MouseDown1Pane select-pane -t = \\; send-keys -M
"""
OLD_DEFAULTS = {"composer.queue": ("alt+enter",), "composer.recall_queued": ("alt+up",), "canvas.toggle": ("ctrl+g",)}


class GatedTransport(FakeAGUITransport):
    """Holds every run open (before `RunFinished`) until `gate` is set."""

    def __init__(self, turns: list[list[BaseEvent]] | None = None) -> None:
        super().__init__(turns or [])
        self.gate = asyncio.Event()

    async def stream_run(
        self,
        prompt: UserMessageContent | None = None,
        *,
        resume: list[InterruptDecision] | None = None,
        forwarded_props: dict[str, Any] | None = None,
    ) -> AsyncIterator[BaseEvent]:
        self.received_prompts.append(prompt)
        self.received_resumes.append(resume)
        self.received_forwarded_props.append(forwarded_props)
        for ev in self._turns.pop(0) if self._turns else []:
            if isinstance(ev, RunFinishedEvent):
                await self.gate.wait()
            asking = isinstance(ev, CustomEvent) and ev.name == ASK_USER_EVENT_NAME
            if asking:
                self._answered.clear()
            yield ev
            if asking:
                await self._answered.wait()
            await asyncio.sleep(0)


def _run_turn(*extra: BaseEvent) -> list[BaseEvent]:
    return [
        RunStartedEvent(thread_id="t", run_id="r"),
        *extra,
        RunFinishedEvent(thread_id="t", run_id="r", outcome=RunFinishedSuccessOutcome()),
    ]


def _sentinel_editor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path / "visual.log"
    script = tmp_path / "visual.sh"
    script.write_text(f"#!/bin/sh\necho call >> '{log}'\nprintf ' [edited-by-sentinel]' >> \"$1\"\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("VISUAL", str(script))
    return log


def _calls(log: Path) -> int:
    return len(log.read_text().splitlines()) if log.exists() else 0


def _app(tmp_path: Path, transport: FakeAGUITransport, overrides: dict[str, Any] | None = None) -> AraTuiApp:
    cfg = overrides if overrides is not None else {}
    return AraTuiApp(transport, workspace_dir=tmp_path, keymap_loader=lambda: cfg)


async def _start_busy_run(app: AraTuiApp, pilot: Any, text: str = "first") -> None:
    editor = app.query_one(Composer).editor
    editor.focus()
    editor.insert(text)
    await pilot.press("enter")
    await wait_for_ui(pilot, lambda: app._turns.run_active)


def test_ctrl_g_toggles_canvas_without_editor_and_preserves_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = _sentinel_editor(tmp_path, monkeypatch)

    async def _run() -> None:
        app = _app(tmp_path, FakeAGUITransport([]))
        async with app.run_test(size=(110, 30)) as pilot:
            composer = app.query_one(Composer)
            composer.editor.insert("ara-smoke-draft-42")
            composer.add_attachments([ClipboardAttachment(name="a.txt", mime_type="text/plain", kind="text", size_bytes=2, text_content="hi")])
            await pilot.press("ctrl+g")
            await wait_for_ui(pilot, lambda: app._canvas_open)
            header = str(app.query_one(".canvas-status", Static).render())
            assert app.query_one("#canvas-empty").display and "Ctrl+G" in header
            assert _calls(log) == 0
            assert composer.editor.text == "ara-smoke-draft-42" and len(composer.attachments) == 1
            await pilot.press("ctrl+g")
            await pilot.pause()
            assert not app._canvas_open and _calls(log) == 0
            assert composer.editor.text == "ara-smoke-draft-42" and len(composer.attachments) == 1

    asyncio.run(_run())


def test_leader_e_and_ctrl_e_open_visual_once_and_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = _sentinel_editor(tmp_path, monkeypatch)

    async def _run() -> None:
        app = _app(tmp_path, FakeAGUITransport([]))
        async with app.run_test(size=(110, 30)) as pilot:
            editor = app.query_one(Composer).editor
            editor.insert("draft")
            await pilot.press("ctrl+x")
            assert app._keys.leader_active
            assert "e editor" in app.query_one(ActivityBar).hint and "Esc cancel" in app.query_one(ActivityBar).hint
            await pilot.press("e")
            await wait_for_ui(pilot, lambda: _calls(log) == 1)
            assert _calls(log) == 1 and editor.text == "draft [edited-by-sentinel]"
            assert not app._keys.leader_active and not app.query_one(ActivityBar).hint
            await pilot.press("ctrl+x", "ctrl+e")
            await wait_for_ui(pilot, lambda: _calls(log) == 2)
            assert editor.text == "draft [edited-by-sentinel] [edited-by-sentinel]"
            await app.execute_slash_command("/edit")
            assert _calls(log) == 3

    asyncio.run(_run())


def test_ctrl_q_never_quits_and_leader_escape_keeps_run(tmp_path: Path) -> None:
    async def _run() -> None:
        transport = GatedTransport([_run_turn()])
        app = _app(tmp_path, transport)
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.press("ctrl+q")
            await pilot.pause(0.05)
            assert app.is_running and app.return_code is None
            await _start_busy_run(app, pilot)
            await pilot.press("ctrl+q")
            await pilot.pause(0.05)
            assert app.is_running and app._turns.run_active
            # Leader + Escape cancels ONLY the chord: run stays active, Canvas untouched.
            await pilot.press("ctrl+x", "escape")
            await pilot.pause()
            assert not app._keys.leader_active and app._turns.run_active
            # Unknown chord key cancels gracefully and never leaks into the composer.
            await pilot.press("ctrl+x", "z")
            await pilot.pause()
            assert not app._keys.leader_active and app.query_one(Composer).editor.text == ""
            assert "is not bound" in app.query_one(ActivityBar).hint
            transport.gate.set()
            await wait_for_ui(pilot, lambda: not app._turns.run_active)

    asyncio.run(_run())


def test_tab_queues_when_busy_and_up_recalls_queue_before_history(tmp_path: Path) -> None:
    async def _run() -> None:
        transport = GatedTransport([_run_turn(), _run_turn()])
        app = _app(tmp_path, transport)
        async with app.run_test(size=(110, 30)) as pilot:
            editor = app.query_one(Composer).editor
            editor.insert("idle draft")
            await pilot.press("tab")  # Idle: Tab is not a queue key (focus traversal).
            await pilot.pause()
            assert not app._queued_prompts and editor.text == "idle draft"
            editor.clear()
            await _start_busy_run(app, pilot)
            editor.focus()
            editor.insert("/he")  # Suggestions open: Tab accepts the suggestion, never queues.
            await wait_for_ui(pilot, lambda: app.query_one(SuggestionPopup).is_open)
            await pilot.press("tab")
            await pilot.pause()
            assert not app._queued_prompts and editor.text.startswith("/help")
            editor.clear()
            editor.insert("follow-up")
            await pilot.press("tab")
            await wait_for_ui(pilot, lambda: len(app._queued_prompts) == 1)
            assert editor.text == "" and "1 queued" in str(app.query_one(Composer).border_title)
            await pilot.press("up")  # Empty composer + queue: recall beats prompt history.
            await pilot.pause()
            assert not app._queued_prompts and editor.text == "follow-up"
            editor.clear()
            await pilot.press("ctrl+x", "u")  # Leader recall with an empty queue is a no-op notice.
            await pilot.pause()
            assert editor.text == ""
            await pilot.press("up", "up")  # Empty queue: Up falls back to prompt history.
            await pilot.pause()
            assert editor.text == "first"
            transport.gate.set()

    asyncio.run(_run())


def test_newline_keys_effort_cycle_and_ctrl_c_smoke_exit(tmp_path: Path) -> None:
    async def _run() -> None:
        app = _app(tmp_path, FakeAGUITransport([]))
        async with app.run_test(size=(110, 30)) as pilot:
            editor = app.query_one(Composer).editor
            editor.insert("a")
            await pilot.press("ctrl+j")
            editor.insert("b")
            await pilot.press("shift+enter")
            editor.insert("c")
            assert editor.text == "a\nb\nc"
            await pilot.press("shift+tab")
            await pilot.pause()
            assert app.transport.reasoning_effort == "none"
            # tui-smoke.py exit sequence: Esc (no-op), Ctrl+C clears, Ctrl+C arms, Ctrl+C quits.
            await pilot.press("escape", "ctrl+c")
            await pilot.pause()
            assert editor.text == "" and app.is_running
            await pilot.press("ctrl+c", "ctrl+c")
        assert app.return_code == 0

    asyncio.run(_run())


def test_escape_dismisses_one_layer_per_press(tmp_path: Path) -> None:
    ask = CustomEvent(
        name=ASK_USER_EVENT_NAME,
        value={"request_id": "req-1", "questions": [{"header": "C", "question": "Pick", "options": [{"label": "A"}]}]},
    )

    async def _run() -> None:
        transport = GatedTransport([_run_turn(ask)])
        app = _app(tmp_path, transport)
        async with app.run_test(size=(110, 32)) as pilot:
            await _start_busy_run(app, pilot)
            await wait_for_ui(pilot, lambda: bool(app.query(AskUserCard)))
            editor = app.query_one(Composer).editor
            editor.focus()
            await pilot.press("ctrl+g")
            editor.insert("/he")
            await wait_for_ui(pilot, lambda: app.query_one(SuggestionPopup).is_open)
            await pilot.press("ctrl+x")
            layers = [
                lambda: not app._keys.leader_active and app.query_one(SuggestionPopup).is_open,
                lambda: not app.query_one(SuggestionPopup).is_open and bool(app.query(AskUserCard)),
                lambda: not app.query(AskUserCard) and app._canvas_open,
                lambda: not app._canvas_open and app._turns.run_active,
                lambda: not app._turns.run_active,
            ]
            for expected in layers:
                editor.focus()
                await pilot.press("escape")
                await wait_for_ui(pilot, expected)
                assert expected()
            assert transport.ask_user_answers == [("req-1", {}, {}, True)]

    asyncio.run(_run())


def test_canvas_pages_leader_digits_brackets_and_escaped_titles(tmp_path: Path) -> None:
    async def _run() -> None:
        app = _app(tmp_path, FakeAGUITransport([]))
        async with app.run_test(size=(120, 30)) as pilot:
            app.state.canvas_pages = [
                {"id": "main", "title": "Main", "order": []},
                {"id": "ops", "title": "[bold]Ops[/bold] [x", "order": []},
            ]
            await pilot.press("ctrl+x", "2")
            await wait_for_ui(pilot, lambda: app._canvas_open)
            assert app.state.resolved_active_page_id() == "ops"
            header = str(app.query_one(".canvas-status", Static).render())
            assert "[bold]Ops[/bold] [x" in str(app.query_one(".canvas-current-page", CanvasPageTab).label)
            assert "[/] pages" in header
            editor = app.query_one(Composer).editor
            await pilot.press("left_square_bracket")  # Composer focused: `[` types, never pages.
            assert editor.text == "[" and app.state.resolved_active_page_id() == "ops"
            app.query_one("#canvas-pane").focus()
            await pilot.press("left_square_bracket")
            await pilot.pause()
            assert app.state.resolved_active_page_id() == "main"
            await pilot.press("right_square_bracket")
            await pilot.pause()
            assert app.state.resolved_active_page_id() == "ops"
            await pilot.press("ctrl+x", "f", "ctrl+x", "l")
            await pilot.pause()
            assert app._canvas.follow_agent is False and app._canvas.layout_mode == "canvas-first"

    asyncio.run(_run())


def test_palette_opens_from_keys_slash_and_leader(tmp_path: Path) -> None:
    async def _run() -> None:
        app = _app(tmp_path, FakeAGUITransport([]))
        async with app.run_test(size=(110, 30)) as pilot:
            for keys in (("ctrl+p",), ("ctrl+x", "p")):
                await pilot.press(*keys)
                await wait_for_ui(pilot, lambda: CommandPalette.is_open(app))
                assert CommandPalette.is_open(app)
                await pilot.press("ctrl+x")  # Modal owns input: no leader mode inside the palette.
                assert not app._keys.leader_active
                await pilot.press("escape")
                await wait_for_ui(pilot, lambda: not CommandPalette.is_open(app))
            await app.execute_slash_command("/actions")
            await wait_for_ui(pilot, lambda: CommandPalette.is_open(app))
            assert CommandPalette.is_open(app)

    asyncio.run(_run())


def test_config_override_reload_keeps_last_valid_and_keys_reports_tmux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fake_tmux() -> str:
        return OMARCHY_ROOT_KEYS

    monkeypatch.setattr(keymap_commands, "read_tmux_root_keys", _fake_tmux)
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,1,0")

    async def _run() -> None:
        cfg: dict[str, Any] = {"canvas.toggle": "f5", "view.toggle_tools": []}
        app = _app(tmp_path, FakeAGUITransport([]), cfg)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+g", "ctrl+o")
            await pilot.pause()
            assert not app._canvas_open and not app._tools_expanded
            await pilot.press("f5")
            await wait_for_ui(pilot, lambda: app._canvas_open)
            await pilot.press("f5")
            # Invalid reload (reserved alias + unknown id) keeps the last valid keymap.
            cfg.clear()
            cfg.update({"canvas.toggle": "ctrl+i", "nope.action": "f9"})
            await app.execute_slash_command("/reload")
            notices = " ".join(str(getattr(i, "text", "")) for i in app.state.items)
            assert "indistinguishable from 'tab'" in notices and "unknown action id 'nope.action'" in notices
            assert app.key_hint("canvas.toggle") == "F5"
            cfg.clear()
            cfg.update({"canvas.toggle": ["f6", "leader c"], "composer.queue": "alt+enter"})
            await app.execute_slash_command("/reload")
            assert app.keymap.labels("canvas.toggle") == ["F6", "Ctrl+X c"]
            await pilot.press("f6")
            await wait_for_ui(pilot, lambda: app._canvas_open)
            assert "F6" in str(app.query_one(".canvas-status", Static).render())
            await app.execute_slash_command("/keys")
            keys_text = next(str(i.text) for i in reversed(app.state.items) if "Effective keymap" in str(getattr(i, "text", "")))
            assert "canvas.toggle" in keys_text and "[config]" in keys_text and "F6, Ctrl+X c" in keys_text
            assert "M-Enter (alt+enter) shadows composer.queue" in keys_text
            assert "M-Up" not in keys_text  # recall stays on `up`, not tmux-shadowed `alt+up`

    asyncio.run(_run())


def test_build_keymap_validation_and_tmux_root_conflict_detector() -> None:
    defaults = build_keymap().keymap
    assert not build_keymap().issues
    assert defaults.direct("ctrl+q") == () and defaults.leader_key == "ctrl+x"
    assert defaults.leader_hint().startswith(
        "Ctrl+X → c canvas · e editor · q queue · u recall · f follow · l layout · [/] pages · p palette"
    )
    assert normalize_key("Ctrl+Shift+V") == "ctrl+shift+v" and normalize_key("[") == "left_square_bracket"
    assert tmux_key_to_textual("M-Enter") == "alt+enter" and tmux_key_to_textual("BTab") == "shift+tab"

    # Omarchy's root table never shadows the new defaults, but did shadow the old alt+ keys.
    assert detect_tmux_root_conflicts(defaults.effective_direct_keys(), OMARCHY_ROOT_KEYS) == []
    shadowed = {(c.tmux_key, c.action_id) for c in detect_tmux_root_conflicts(OLD_DEFAULTS, OMARCHY_ROOT_KEYS)}
    assert shadowed == {("M-Enter", "composer.queue"), ("M-Up", "composer.recall_queued")}

    overlap = build_keymap(overrides={"view.clear": "f7", "view.toggle_tools": "f7"})
    assert overlap.fatal and any("bound to both" in m for m in overlap.messages)
    printable = build_keymap(overrides={"view.clear": "x"})
    assert printable.fatal
    space_printable = build_keymap(overrides={"canvas.toggle": "space"})
    assert space_printable.fatal
    moved = build_keymap(overrides={"view.toggle_tools": "ctrl+g"})
    assert not moved.fatal and moved.keymap.labels("canvas.toggle") == ["Ctrl+X c", "Ctrl+X g"]
    leader = build_keymap(overrides={"app.leader": "ctrl+b", "canvas.toggle": "ctrl+b c"}).keymap
    assert leader.labels("canvas.toggle") == ["Ctrl+B c"] and leader.chord("c") is not None
    custom = build_keymap([("ctrl+k", "toggle_tools", "Tools"), ("ctrl+e", "canvas.toggle", "")]).keymap
    assert custom.direct("ctrl+k")[0].action.target == "toggle_tools"
    assert custom.labels("canvas.toggle") == ["Ctrl+E"]


def test_ctrl_c_cancels_busy_run_with_canvas_open_and_cancels_leader(tmp_path: Path) -> None:
    async def _run() -> None:
        transport = GatedTransport([_run_turn()])
        app = _app(tmp_path, transport)
        async with app.run_test(size=(100, 30)) as pilot:
            await _start_busy_run(app, pilot, "long task")
            await pilot.press("ctrl+g")
            await wait_for_ui(pilot, lambda: app._canvas_open)
            # Ctrl+X then Ctrl+C cancels leader mode cleanly without leaking into composer.
            await pilot.press("ctrl+x")
            assert app._keys.leader_active
            await pilot.press("ctrl+c")
            assert not app._keys.leader_active and app._is_busy
            # Ctrl+C while busy with Canvas open cancels the active run on first press.
            await pilot.press("ctrl+c")
            await wait_for_ui(pilot, lambda: not app._is_busy)
            assert app._canvas_open

    asyncio.run(_run())


def test_prompt_history_filters_inserts_and_cancels_without_sending(tmp_path: Path) -> None:
    async def _run() -> None:
        transport = FakeAGUITransport([])
        app = _app(tmp_path, transport)
        async with app.run_test(size=(58, 18)) as pilot:
            editor = app.query_one(Composer).editor
            await pilot.press("ctrl+r")
            assert "No previous" in app.query_one(ActivityBar).hint
            editor.record_history("shown twice")
            editor.record_history("line one\nunique match")
            editor.record_history("shown twice")
            assert editor.recent_prompts() == ["shown twice", "line one\nunique match"]
            editor.insert("draft ")
            await pilot.press("ctrl+r", "s", "escape")
            await pilot.pause()
            assert editor.has_focus and editor.text == "draft "
            await pilot.press("ctrl+r", "u", "n", "i", "enter")
            await pilot.pause()
            assert editor.has_focus and editor.text == "draft line one\nunique match"
            assert not transport.received_prompts

    asyncio.run(_run())


def test_shortcuts_and_placeholder_fit_after_terminal_resize(tmp_path: Path) -> None:
    async def _run() -> None:
        app = _app(tmp_path, FakeAGUITransport([]))
        async with app.run_test(size=(90, 22)) as pilot:
            editor = app.query_one(Composer).editor
            assert "ctrl+r" in str(app.query_one(".welcome-hints", Static).content)
            assert "Ctrl+V" in str(editor.placeholder)
            await pilot.resize_terminal(35, 12)
            await pilot.pause()
            assert len(str(editor.placeholder)) <= editor.size.width
            assert app.query_one(".welcome-title").region.y >= 0
            assert app.query_one(".welcome-hints").size.height <= 2
            editor.record_history("previous")
            editor.insert("draft")
            await pilot.press("up")
            assert editor.cursor_location == (0, len("previous"))
            await pilot.press("down")
            assert editor.text == "draft" and editor.cursor_location == (0, len("draft"))

    asyncio.run(_run())
