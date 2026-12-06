"""Textual Pilot tests for `/model` picker, `/resume` picker, and `/` & `@` autocomplete."""

from __future__ import annotations

import asyncio
from pathlib import Path

from conftest import wait_for_ui
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from ara.core.plugins import PluginRegistry
from ara.core.session import AraRuntime, ModelChoice
from ara.core.sessions import SessionStore
from ara.tui.app import AraTuiApp
from ara.tui.customizations import TuiCustomizations
from ara.tui.models import AssistantMessageItem, UserPromptItem
from ara.tui.transport import InProcessAGUITransport
from ara.tui.widgets import Composer, InlinePickerPanel, StatusFooter, SuggestionPopup


def _simple_model() -> FunctionModel:
    async def _stream(messages: list[ModelMessage], _info: AgentInfo):
        yield f"reply #{len(messages)}"

    def _sync(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(f"reply #{len(messages)}")])

    return FunctionModel(_sync, stream_function=_stream)


def test_tui_slash_and_at_autocomplete_popup(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("hello\n", encoding="utf-8")

    agent = Agent(_simple_model(), name="ara")
    transport = InProcessAGUITransport(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    app = AraTuiApp(
        transport,
        workspace_dir=tmp_path,
        customizations=TuiCustomizations(),
    )

    async def _run() -> None:
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            composer = app.query_one(Composer)
            popup = app.query_one(SuggestionPopup)

            # 1. Typing `/mo` opens command autocomplete; Tab completes `/model `
            composer.editor.load_text("/mo")
            composer.editor.move_cursor((0, 3))
            await pilot.pause()
            assert popup.is_open
            assert popup.selected_item is not None
            assert popup.selected_item.value == "/model"

            await pilot.press("tab")
            await pilot.pause()
            assert composer.editor.text == "/model "
            assert not popup.is_open

            # 2. Typing `@RE` opens file autocomplete; Enter inserts `@README.md ` without submitting
            composer.editor.load_text("read @RE")
            composer.editor.move_cursor((0, 8))
            await wait_for_ui(pilot, lambda: popup.is_open)
            assert popup.is_open
            assert popup.selected_item is not None
            assert popup.selected_item.value == "README.md"

            await pilot.press("enter")
            await pilot.pause()
            assert composer.editor.text == "read @README.md "
            assert not popup.is_open

            # 3. Cursor movement off `@RE` hides popup; mid-token completion replaces full suffix
            composer.editor.load_text("check @READfoo and more")
            composer.editor.move_cursor((0, 11))  # cursor right after `@READ`
            await pilot.pause()
            assert popup.is_open
            await pilot.press("tab")
            await pilot.pause()
            assert composer.editor.text == "check @README.md  and more"
            assert not popup.is_open

            composer.editor.load_text("see @RE ok")
            composer.editor.move_cursor((0, 7))
            await pilot.pause()
            assert popup.is_open
            composer.editor.move_cursor((0, 10))  # moved off `@RE` token
            await pilot.pause()
            assert not popup.is_open

            # 4. Escape dismisses popup cleanly
            composer.editor.load_text("/he")
            composer.editor.move_cursor((0, 3))
            await pilot.pause()
            assert popup.is_open
            await pilot.press("escape")
            await pilot.pause()
            assert not popup.is_open

    asyncio.run(_run())


def test_tui_model_picker_switches_model_live(tmp_path: Path) -> None:
    agent = Agent(_simple_model(), name="ara")
    runtime = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    switched: list[str] = []

    async def fake_discover() -> list[ModelChoice]:
        return [
            ModelChoice(model_ref="chatgpt:gpt-6.2-sol", provider="chatgpt", context_window=200_000),
            ModelChoice(model_ref="claude:claude-opus-5-5", provider="claude", context_window=200_000),
        ]

    def fake_set_model(ref: str) -> str:
        switched.append(ref)
        runtime._model_label = ref
        runtime._context_window = 200_000
        return ref

    runtime.discover_models = fake_discover  # type: ignore[method-assign]
    runtime.set_model = fake_set_model  # type: ignore[method-assign]

    transport = InProcessAGUITransport(runtime=runtime)
    app = AraTuiApp(
        transport,
        workspace_dir=tmp_path,
        customizations=TuiCustomizations(),
    )

    async def _run() -> None:
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await app.execute_slash_command("/model")
            picker = app.query_one(InlinePickerPanel)
            await wait_for_ui(
                pilot,
                lambda: picker.is_open and any("claude" in opt.value for opt in picker._all_options),
            )
            assert picker.is_open
            assert picker.kind == "model"

            # Filter to claude and press Enter
            await pilot.press("c", "l", "a", "u", "d", "e")
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()

            assert not picker.is_open
            assert switched == ["claude:claude-opus-5-5"]
            assert app.query_one(StatusFooter).model_label == "claude:claude-opus-5-5"

    asyncio.run(_run())


def test_tui_resume_picker_and_continue_flag(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")
    agent = Agent(_simple_model(), name="py")

    # Seed one persisted session in tmp_path
    seed_rt = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        session_store=store,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
        thread_id="deadbeef-1234-5678-9012-abcdefabcdef",
    )

    async def _seed() -> None:
        async for _ in seed_rt.stream_run("Remember secret 42"):
            pass

    asyncio.run(_seed())

    # 1. Open TUI and resume via `/resume` interactive picker
    rt1 = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        session_store=store,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    app1 = AraTuiApp(
        InProcessAGUITransport(runtime=rt1),
        workspace_dir=tmp_path,
        customizations=TuiCustomizations(),
    )

    async def _run_picker() -> None:
        async with app1.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await app1.execute_slash_command("/resume")
            await pilot.pause()

            picker = app1.query_one(InlinePickerPanel)
            assert picker.is_open
            assert picker.kind == "resume"

            await pilot.press("enter")
            await pilot.pause()

            assert not picker.is_open
            assert rt1.thread_id == "deadbeef-1234-5678-9012-abcdefabcdef"
            assert any(
                isinstance(it, UserPromptItem) and "Remember secret 42" in it.text
                for it in app1.state.items
            )
            assert any(
                isinstance(it, AssistantMessageItem) and "reply #1" in it.text
                for it in app1.state.items
            )

    asyncio.run(_run_picker())

    # 2. Launch with `continue_session=True` (`ara -c`) auto-resumes on mount
    rt2 = AraRuntime(
        agent,
        workspace_dir=tmp_path,
        plugins=PluginRegistry(load_entry_points=False),
        session_store=store,
        enable_workspace=False,
        enable_permissions=False,
        enable_ask_user=False,
    )
    app2 = AraTuiApp(
        InProcessAGUITransport(runtime=rt2),
        workspace_dir=tmp_path,
        customizations=TuiCustomizations(),
        continue_session=True,
    )

    async def _run_continue() -> None:
        async with app2.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert rt2.thread_id == "deadbeef-1234-5678-9012-abcdefabcdef"
            assert any(
                isinstance(it, UserPromptItem) and "Remember secret 42" in it.text
                for it in app2.state.items
            )

    asyncio.run(_run_continue())
