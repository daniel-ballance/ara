"""Tests for TUI OS clipboard reading, paste shortcuts, right-click > Paste menu, and multimodal runs."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from ag_ui.core import ImageInputContent, InputContentDataSource, MessagesSnapshotEvent, TextInputContent, UserMessage
from pydantic_ai import Agent
from pydantic_ai.messages import BinaryContent, ModelMessage, ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from textual import events

from ara.tui.app import AraTuiApp
from ara.tui.clipboard import (
    ClipboardAttachment,
    ClipboardPayload,
    build_tui_prompt_payload,
    load_attachment_from_bytes,
    parse_pasted_file_paths,
    read_system_clipboard,
)
from ara.tui.state import TranscriptState
from ara.tui.transport import InProcessAGUITransport
from ara.tui.widgets import Composer, ComposerContextMenu, UserPromptBlock

_PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
_PNG_B64 = base64.b64encode(_PNG_BYTES).decode("ascii")


def test_parse_pasted_file_paths_handles_uris_quotes_escapes_and_ignores_prose(tmp_path: Path) -> None:
    shot = tmp_path / "Screen Shot.png"
    shot.write_bytes(_PNG_BYTES)
    pdf = tmp_path / "spec.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF")

    assert parse_pasted_file_paths(shot.as_uri()) == [shot.resolve()]
    assert parse_pasted_file_paths(f"'{shot}'") == [shot.resolve()]
    escaped = str(shot).replace(" ", r"\ ")
    assert parse_pasted_file_paths(f"{escaped} {pdf}") == [shot.resolve(), pdf.resolve()]
    assert parse_pasted_file_paths(f"{shot.as_uri()}\n{pdf.as_uri()}") == [shot.resolve(), pdf.resolve()]

    # Normal text & bare relative names must NEVER be misclassified as pasted files.
    assert parse_pasted_file_paths("hello world") == []
    assert parse_pasted_file_paths("Screen Shot.png") == []
    assert parse_pasted_file_paths("/definitely/does/not/exist.png") == []


def test_read_system_clipboard_backends(tmp_path: Path) -> None:
    doc = tmp_path / "notes.txt"
    doc.write_text("hello from file", encoding="utf-8")

    # macOS screenshot
    def _macos_runner(argv: Any, _timeout: float) -> tuple[int, bytes, bytes]:
        assert argv[0] == "osascript"
        return 0, json.dumps({"kind": "image", "mime": "image/png", "data": _PNG_B64}).encode(), b""

    res = read_system_clipboard(
        platform="darwin",
        env={},
        which=lambda cmd: f"/usr/bin/{cmd}" if cmd == "osascript" else None,
        runner=_macos_runner,
    )
    assert res.backend == "macos"
    assert len(res.attachments) == 1
    assert res.attachments[0].kind == "image"
    assert res.attachments[0].mime_type == "image/png"

    # Wayland file list via wl-paste
    def _wayland_runner(argv: Any, _timeout: float) -> tuple[int, bytes, bytes]:
        if "--list-types" in argv:
            return 0, b"text/uri-list\ntext/plain\n", b""
        if "text/uri-list" in argv:
            return 0, f"{doc.as_uri()}\n".encode(), b""
        return 1, b"", b""

    res_wl = read_system_clipboard(
        platform="linux",
        env={"WAYLAND_DISPLAY": "wayland-0"},
        which=lambda cmd: f"/usr/bin/{cmd}" if cmd == "wl-paste" else None,
        runner=_wayland_runner,
    )
    assert res_wl.backend == "wl-paste"
    assert len(res_wl.attachments) == 1
    assert res_wl.attachments[0].name == "notes.txt"
    assert res_wl.attachments[0].kind == "text"
    assert res_wl.attachments[0].text_content == "hello from file"

    # X11 screenshot via xclip
    def _xclip_runner(argv: Any, _timeout: float) -> tuple[int, bytes, bytes]:
        if "TARGETS" in argv:
            return 0, b"TARGETS\nimage/png\n", b""
        if "image/png" in argv:
            return 0, _PNG_BYTES, b""
        return 1, b"", b""

    res_x11 = read_system_clipboard(
        platform="linux",
        env={"DISPLAY": ":0"},
        which=lambda cmd: f"/usr/bin/{cmd}" if cmd == "xclip" else None,
        runner=_xclip_runner,
    )
    assert res_x11.backend == "xclip"
    assert len(res_x11.attachments) == 1
    assert res_x11.attachments[0].kind == "image"

    # Windows screenshot via powershell
    def _win_runner(argv: Any, _timeout: float) -> tuple[int, bytes, bytes]:
        assert argv[0] == "powershell"
        return 0, json.dumps({"kind": "image", "mime": "image/png", "data": _PNG_B64}).encode(), b""

    res_win = read_system_clipboard(
        platform="win32",
        env={},
        which=lambda cmd: f"C:/Windows/{cmd}" if cmd == "powershell" else None,
        runner=_win_runner,
    )
    assert res_win.backend == "powershell"
    assert len(res_win.attachments) == 1
    assert res_win.attachments[0].kind == "image"


def test_transcript_state_applies_multimodal_messages_snapshot() -> None:
    state = TranscriptState()
    snap = MessagesSnapshotEvent(
        messages=[
            UserMessage(
                id="u1",
                role="user",
                content=[
                    TextInputContent(text="Check screenshot"),
                    ImageInputContent(
                        source=InputContentDataSource(type="data", value=_PNG_B64, mime_type="image/png"),
                        metadata={"filename": "shot.png", "sizeBytes": len(_PNG_BYTES)},
                    ),
                ],
            )
        ]
    )
    state.apply(snap)
    assert len(state.items) == 1
    item = state.items[0]
    assert item.kind == "user"
    assert item.text == "Check screenshot"
    assert len(item.attachments) == 1
    assert item.attachments[0].name == "shot.png"
    assert item.attachments[0].kind == "image"


def _make_recording_app(tmp_path: Path) -> tuple[AraTuiApp, list[object]]:
    seen_user_contents: list[object] = []

    def _model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if isinstance(part, UserPromptPart):
                        seen_user_contents.append(part.content)
        return ModelResponse(parts=[TextPart(content="Received attachment!")])

    async def _stream_model(messages: list[ModelMessage], _info: AgentInfo):
        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if isinstance(part, UserPromptPart):
                        seen_user_contents.append(part.content)
        yield "Received attachment!"

    agent = Agent(FunctionModel(_model, stream_function=_stream_model), name="ara-tui-test")
    transport = InProcessAGUITransport(
        agent,
        workspace_dir=tmp_path,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        enable_a2ui=False,
    )
    app = AraTuiApp(transport, workspace_dir=tmp_path)
    return app, seen_user_contents


def test_tui_ctrl_v_pastes_screenshot_and_submits_multimodal(tmp_path: Path) -> None:
    app, seen = _make_recording_app(tmp_path)
    att = load_attachment_from_bytes(_PNG_BYTES, name="clip.png", mime_type="image/png")

    async def _fake_clipboard() -> ClipboardPayload:
        return ClipboardPayload(attachments=[att], backend="test")

    async def _run() -> None:
        with patch("ara.tui.app.read_system_clipboard_async", side_effect=_fake_clipboard):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                composer = app.query_one(Composer)
                composer.editor.focus()

                await pilot.press("ctrl+v")
                await pilot.pause()
                assert len(composer.attachments) == 1
                assert composer.attachments[0].name == "clip.png"

                composer.editor.insert("Analyze this screenshot")
                await pilot.press("enter")
                for _ in range(20):
                    await pilot.pause(0.02)
                    if seen:
                        break

                assert len(composer.attachments) == 0
                assert len(seen) == 1
                content = seen[0]
                assert isinstance(content, list)
                assert any(isinstance(x, BinaryContent) and x.media_type == "image/png" for x in content)
                blocks = list(app.query(UserPromptBlock))
                assert len(blocks) == 1

    asyncio.run(_run())


def test_tui_right_click_context_menu_paste_attaches_file(tmp_path: Path) -> None:
    app, _seen = _make_recording_app(tmp_path)
    att = load_attachment_from_bytes(_PNG_BYTES, name="menu-shot.png", mime_type="image/png")

    async def _fake_clipboard() -> ClipboardPayload:
        return ClipboardPayload(attachments=[att], backend="test")

    async def _run() -> None:
        with patch("ara.tui.app.read_system_clipboard_async", side_effect=_fake_clipboard):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                composer = app.query_one(Composer)
                menu = app.query_one(ComposerContextMenu)
                assert not menu.is_open

                # Right-click inside the composer editor opens the Paste context menu.
                await pilot.click("#composer-input", button=3)
                await pilot.pause()
                assert menu.is_open

                # Click the "Paste" action in the context menu.
                await pilot.click("#ctx-paste")
                await pilot.pause()
                assert not menu.is_open
                assert len(composer.attachments) == 1
                assert composer.attachments[0].name == "menu-shot.png"

    asyncio.run(_run())


def test_tui_bracketed_paste_file_path_and_empty_paste(tmp_path: Path) -> None:
    app, _seen = _make_recording_app(tmp_path)
    local_img = tmp_path / "pasted-on-disk.png"
    local_img.write_bytes(_PNG_BYTES)
    clip_img = load_attachment_from_bytes(_PNG_BYTES, name="empty-paste-shot.png", mime_type="image/png")

    async def _fake_clipboard() -> ClipboardPayload:
        return ClipboardPayload(attachments=[clip_img], backend="test")

    async def _run() -> None:
        with patch("ara.tui.app.read_system_clipboard_async", side_effect=_fake_clipboard):
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                composer = app.query_one(Composer)
                composer.editor.focus()

                # 1. Bracketed paste of a local file path stages the file without dumping path text.
                composer.editor.post_message(events.Paste(str(local_img)))
                await pilot.pause()
                assert composer.editor.text == ""
                assert [a.name for a in composer.attachments] == ["pasted-on-disk.png"]

                # 2. Empty bracketed paste triggers OS clipboard image check.
                composer.editor.post_message(events.Paste(""))
                await pilot.pause()
                assert [a.name for a in composer.attachments] == [
                    "pasted-on-disk.png",
                    "empty-paste-shot.png",
                ]

                # 3. Backspace on empty composer removes the last staged attachment.
                await pilot.press("backspace")
                await pilot.pause()
                assert [a.name for a in composer.attachments] == ["pasted-on-disk.png"]

    asyncio.run(_run())

    payload, display = build_tui_prompt_payload("check", [clip_img])
    assert isinstance(payload, list)
    assert display == "check"
