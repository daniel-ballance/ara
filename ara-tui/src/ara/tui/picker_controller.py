"""Inline pickers (`/model`, `/effort`, `/resume`, `/tree`) and `/` + `@` autocomplete controller."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from httpx2 import HTTPError
from textual.containers import VerticalScroll

from ara.core import format_reasoning_effort, normalize_reasoning_effort
from ara.core.protocol import EFFORT_CYCLE
from ara.providers import format_model_display_name
from ara.tui.commands import all_slash_suggestions
from ara.tui.widgets import (
    Composer,
    ComposerKeyNavigation,
    InlinePickerPanel,
    PickerOption,
    PickerSelected,
    PickerToggleScope,
    PromptTextArea,
    StatusFooter,
    SuggestionItem,
    SuggestionPopup,
)
from ara.tui.widgets.footer import short_project_name

if TYPE_CHECKING:
    from ara.tui.app import AraTuiApp

_TUI_EFFORT_CYCLE: tuple[str | None, ...] = (None, "none", *EFFORT_CYCLE, "max", "adaptive")

_EFFORT_CHOICES: tuple[tuple[str, str, str], ...] = (
    ("default", "Default", "Model or agent default"),
    ("none", "None", "Disable extended reasoning"),
    ("minimal", "Minimal", "Lightest reasoning pass"),
    ("low", "Low", "Fast, brief thinking"),
    ("medium", "Medium", "Balanced speed and depth"),
    ("high", "High", "Deep multi-step reasoning"),
    ("xhigh", "Extra", "Extended deep reasoning"),
    ("max", "Max", "Maximum reasoning budget"),
    ("adaptive", "Adaptive", "High at turn start and on errors, low after successful tools"),
)


def _iter_workspace_files(root: Path, *, limit: int = 600) -> list[str]:
    ignored = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache"}
    results: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in ignored and not d.startswith("."))
        for fname in sorted(filenames):
            if fname.startswith("."):
                continue
            rel = Path(dirpath, fname).relative_to(root).as_posix()
            results.append(rel)
            if len(results) >= limit:
                return results
    return results


class PickerController:
    """Manages inline pickers, session resume/fork transitions, and live composer autocomplete."""

    def __init__(self, app: AraTuiApp) -> None:
        self._app = app
        self._cached_files: list[str] | None = None
        self._cached_models: list[Any] | None = None
        self._files_task: asyncio.Task[None] | None = None
        self._model_discovery_task: asyncio.Task[None] | None = None
        self._resume_all_workspaces: bool = False
        self._last_suggestion_state: tuple[str, tuple[int, int]] | None = None

    def invalidate_caches(self) -> None:
        self._cached_files = None
        self._cached_models = None

    def cancel_background_tasks(self) -> None:
        for task in (self._model_discovery_task, self._files_task):
            if task is not None and not task.done():
                task.cancel()

    def workspace_files(self) -> list[str]:
        if self._cached_files is None:
            self._cached_files = _iter_workspace_files(self._app.workspace_dir, limit=600)
        return self._cached_files

    def _ensure_files_loaded_async(self, editor: PromptTextArea) -> list[str] | None:
        if self._cached_files is not None:
            return self._cached_files
        if self._files_task is None or self._files_task.done():
            async def _walk() -> None:
                try:
                    files = await asyncio.to_thread(_iter_workspace_files, self._app.workspace_dir, limit=600)
                except Exception:
                    return
                self._cached_files = files
                if self._app.is_mounted and not self._app._unmounting:
                    self.refresh_suggestions(editor, force=True)

            self._files_task = asyncio.create_task(_walk(), name="ara-tui-workspace-files")
        return None

    # --- Live `/` Command & `@` File Autocomplete ---

    def hide_suggestions(self, *, reset_dedup: bool = True) -> None:
        if reset_dedup:
            self._last_suggestion_state = None
        popups = self._app.query(SuggestionPopup)
        if popups:
            popups.first().hide()
        composers = self._app.query(Composer)
        if composers:
            composers.first().editor.suggestions_open = False

    def refresh_suggestions(self, editor: PromptTextArea, *, force: bool = False) -> None:
        if not self._app.is_mounted:
            return
        text = editor.text
        cursor = editor.cursor_location
        state_key = (text, cursor)
        if not force and self._last_suggestion_state == state_key:
            return
        self._last_suggestion_state = state_key

        popups = self._app.query(SuggestionPopup)
        if not popups:
            return
        popup = popups.first()

        if not text:
            self.hide_suggestions(reset_dedup=False)
            return

        row, col = cursor

        # 1. `/` slash-command trigger at the start of a single-line composer
        if text.startswith("/") and "\n" not in text and " " not in text and row == 0:
            needle = text.lower()
            all_cmds = all_slash_suggestions(self._app)
            prefix_hits = [it for it in all_cmds if it.value.lower().startswith(needle)]
            sub_hits = [
                it
                for it in all_cmds
                if needle[1:] in it.value.lower() and it not in prefix_hits
            ]
            matches = sorted(prefix_hits + sub_hits, key=lambda it: it.value.lower() != needle)
            if matches:
                popup.show_suggestions(matches, kind="command", token_start=0, token_end=len(text))
                editor.suggestions_open = True
                editor.suggestion_text = text
                return
            self.hide_suggestions(reset_dedup=False)
            return

        # 2. `@` workspace file trigger on the current line at the cursor
        lines = text.split("\n")
        line = lines[row] if 0 <= row < len(lines) else ""
        before = line[:col]
        at_idx = before.rfind("@")
        if at_idx != -1 and (at_idx == 0 or before[at_idx - 1].isspace()):
            query = before[at_idx + 1 :]
            if not any(ch.isspace() for ch in query):
                end_col = col
                while end_col < len(line) and not line[end_col].isspace():
                    end_col += 1
                files = self._ensure_files_loaded_async(editor)
                if files is None:
                    return
                q_low = query.lower()
                matched_files = files[:7] if not q_low else [f for f in files if q_low in f.lower()][:7]
                if matched_files:
                    file_items = [
                        SuggestionItem(value=f, label=f"@{f}", description="file", kind="file")
                        for f in matched_files
                    ]
                    line_offset = sum(len(ln) + 1 for ln in lines[:row])
                    popup.show_suggestions(
                        file_items,
                        kind="file",
                        token_start=line_offset + at_idx,
                        token_end=line_offset + end_col,
                    )
                    editor.suggestions_open = True
                    editor.suggestion_text = text
                    return

        self.hide_suggestions(reset_dedup=False)

    async def handle_composer_key_nav(self, message: ComposerKeyNavigation) -> None:
        popup = self._app.query_one(SuggestionPopup)
        composer = self._app.query_one(Composer)
        if not popup.is_open:
            composer.editor.suggestions_open = False
            return

        if message.key == "escape":
            self.hide_suggestions()
            return
        if message.key == "up":
            popup.move(-1)
            return
        if message.key == "down":
            popup.move(1)
            return

        selected = popup.selected_item
        if selected is None:
            self.hide_suggestions()
            return

        start, end = popup.token_span
        kind = popup.trigger_kind
        self.hide_suggestions()

        if kind == "command":
            if message.key == "enter":
                composer.editor.record_history(selected.value)
                composer.editor.clear()
                await self._app.execute_slash_command(selected.value)
                return
            completed = f"{selected.value} "
            composer.editor.load_text(completed)
            composer.editor.move_cursor((0, len(completed)))
            return

        current = composer.editor.text
        replacement = f"@{selected.value} "
        updated = current[:start] + replacement + current[end:]
        composer.editor.load_text(updated)
        new_pos = start + len(replacement)
        prefix_lines = updated[:new_pos].split("\n")
        composer.editor.move_cursor((len(prefix_lines) - 1, len(prefix_lines[-1])))

    # --- Model & Reasoning Effort ---

    async def switch_model(self, model_ref: str) -> None:
        try:
            new_label = await self._app.transport.switch_model(model_ref)
        except Exception as exc:
            await self._app._apply_actions(
                self._app.state.add_notice(f"Could not switch model: {exc}", level="error")
            )
            return
        footer = self._app.query_one(StatusFooter)
        footer.model_label = new_label
        footer.reasoning_effort = self._app.transport.reasoning_effort
        footer.context_window = self._app.transport.context_window
        pretty = format_model_display_name(new_label)
        if self._app._welcome is not None:
            self._app._welcome.update_metadata(None, new_label, pretty)
        await self._app._apply_actions(self._app.state.add_notice(f"Switched model to {pretty}"))

    async def set_reasoning_effort(self, raw: str | None) -> None:
        try:
            normalized = normalize_reasoning_effort(raw)
            applied = await self._app.transport.switch_reasoning_effort(normalized)
        except NotImplementedError:
            await self._app._apply_actions(
                self._app.state.add_notice(
                    "Reasoning effort is not supported by this transport", level="warning"
                )
            )
            return
        except Exception as exc:
            await self._app._apply_actions(
                self._app.state.add_notice(f"Could not set reasoning effort: {exc}", level="error")
            )
            return
        self._app.query_one(StatusFooter).reasoning_effort = applied
        await self._app._apply_actions(
            self._app.state.add_notice(f"Reasoning effort set to {format_reasoning_effort(applied)}")
        )

    async def cycle_effort(self) -> None:
        if self._app._is_busy:
            return
        current = self._app.transport.reasoning_effort
        try:
            idx = _TUI_EFFORT_CYCLE.index(current)
        except ValueError:
            idx = 0
        nxt = _TUI_EFFORT_CYCLE[(idx + 1) % len(_TUI_EFFORT_CYCLE)]
        await self.set_reasoning_effort(nxt)

    def open_history_picker(self, prompts: list[str]) -> None:
        self.hide_suggestions()
        self._app.query_one(InlinePickerPanel).open_picker(
            kind="history",
            title="Prompt history",
            options=[
                PickerOption(value=text, label=" ".join(text.split())[:120], search_text=text)
                for text in prompts
            ],
            placeholder="Search previous prompts…",
            hint="↑↓ move · enter insert · esc cancel",
        )

    async def open_effort_picker(self) -> None:
        current = self._app.transport.reasoning_effort
        options = [
            PickerOption(
                value=wire,
                label=label,
                detail=f"active · {desc}" if ((wire == "default" and current is None) or wire == current) else desc,
                search_text=f"{wire} {label} {desc}",
            )
            for wire, label, desc in _EFFORT_CHOICES
        ]
        picker = self._app.query_one(InlinePickerPanel)
        picker.open_picker(
            kind="effort",
            title="Reasoning Effort",
            subtitle=f"current: {format_reasoning_effort(current)}",
            options=options,
            placeholder="Filter levels (default, none, minimal, low, medium, high, extra, max, adaptive)…",
            hint="↑↓ move · enter apply · esc cancel",
        )

    def _model_choices_to_options(self, choices: list[Any]) -> list[PickerOption]:
        active = self._app.transport.model_label
        options: list[PickerOption] = []
        for ch in choices:
            ref = ch.model_ref
            pretty = getattr(ch, "display_name", None) or format_model_display_name(ref)
            ctx = f"{ch.context_window // 1000}k" if ch.context_window else ""
            marker = "active" if ref == active else ch.source
            detail = " · ".join(bit for bit in (marker, ctx, ref) if bit)
            options.append(
                PickerOption(
                    value=ref,
                    label=pretty,
                    detail=detail,
                    search_text=f"{pretty} {ref} {ch.provider} {ch.source}",
                )
            )
        return options

    async def open_model_picker(self) -> None:
        picker = self._app.query_one(InlinePickerPanel)
        active = self._app.transport.model_label

        initial_options: list[PickerOption] = []
        if self._cached_models is not None:
            initial_options = self._model_choices_to_options(self._cached_models)
        elif active:
            initial_options = [
                PickerOption(value=active, label=active, detail="active", search_text=active)
            ]

        subtitle = f"current: {active}" if self._cached_models is not None else "discovering signed-in providers…"
        picker.open_picker(
            kind="model",
            title="Select Model",
            subtitle=subtitle,
            options=initial_options,
            placeholder="Filter models (e.g. claude, chatgpt, x, google-ai)…",
            hint="↑↓ move · enter switch · esc cancel",
        )

        discovery_idle = self._model_discovery_task is None or self._model_discovery_task.done()
        if self._cached_models is None and discovery_idle:

            async def _fetch() -> None:
                try:
                    found = await self._app.transport.discover_models()
                except Exception:
                    return
                self._cached_models = list(found)
                if picker.is_open and picker.kind == "model":
                    picker.update_options(
                        self._model_choices_to_options(self._cached_models),
                        title="Select Model",
                        subtitle=f"current: {self._app.transport.model_label} · {len(self._cached_models)} models",
                    )

            self._model_discovery_task = asyncio.create_task(
                _fetch(), name="ara-tui-discover-models"
            )

    # --- Sessions & Turn Tree ---

    async def open_resume_picker(self, *, all_workspaces: bool) -> None:
        self._resume_all_workspaces = all_workspaces
        sessions = await self._app.transport.list_sessions(all_workspaces=all_workspaces, limit=40)
        if not sessions and not all_workspaces:
            any_sessions = await self._app.transport.list_sessions(all_workspaces=True, limit=40)
            if any_sessions:
                self._resume_all_workspaces = True
                sessions = any_sessions

        if not sessions:
            await self._app._apply_actions(
                self._app.state.add_notice("No saved sessions available to resume")
            )
            return

        options: list[PickerOption] = []
        for s in sessions:
            ts = s.updated_at.astimezone().strftime("%m-%d %H:%M")
            ws_bit = f" · {Path(s.workspace_dir).name}" if self._resume_all_workspaces else ""
            title = s.title or "(untitled)"
            options.append(
                PickerOption(
                    value=s.session_id,
                    label=f"{s.session_id[:8]}  {title}",
                    detail=f"{ts} · {s.model} · {s.message_count} msgs{ws_bit}",
                    search_text=f"{s.session_id} {title} {s.model} {s.workspace_dir}",
                )
            )

        scope_label = (
            "all workspaces"
            if self._resume_all_workspaces
            else short_project_name(self._app.workspace_dir)
        )
        picker = self._app.query_one(InlinePickerPanel)
        picker.open_picker(
            kind="resume",
            title="Resume Session",
            subtitle=f"{scope_label} ({len(options)})",
            options=options,
            placeholder="Filter sessions by title, model, or ID…",
            allow_scope_toggle=True,
            hint="↑↓ move · enter resume · tab toggle workspace · esc cancel",
        )

    async def perform_resume(self, session_id: str) -> None:
        if self._app._is_busy:
            self._app._turns.queued_prompts.clear()
            self._app.query_one(Composer).set_queue_count(0)
            await self._app._cancel_active_run()

        try:
            summary, snapshot = await self._app.transport.resume_session(session_id)
        except NotImplementedError:
            await self._app._apply_actions(
                self._app.state.add_notice("Session resume is not supported by this transport", level="warning")
            )
            return
        except Exception as exc:
            await self._app._apply_actions(
                self._app.state.add_notice(f"Could not resume session: {exc}", level="error")
            )
            return
        await self.apply_resumed_snapshot(summary, snapshot)

    async def perform_resume_latest(self) -> None:
        if self._app._is_busy:
            self._app._turns.queued_prompts.clear()
            self._app.query_one(Composer).set_queue_count(0)
            await self._app._cancel_active_run()

        try:
            resumed = await self._app.transport.resume_latest(all_workspaces=False)
        except NotImplementedError:
            return
        if resumed is None:
            await self._app._apply_actions(
                self._app.state.add_notice("No prior session in this workspace; starting fresh")
            )
            return
        summary, snapshot = resumed
        await self.apply_resumed_snapshot(summary, snapshot)

    async def apply_resumed_snapshot(self, summary: Any, snapshot: Any) -> None:
        await self._app._canvas.reset_thread()
        self._app.state.active_thread_id = self._app.transport.thread_id
        await self._app._apply_actions(self._app.state.hydrate_surfaces(None))
        await self._app._dismiss_welcome()
        self._app._reset_usage()
        actions = self._app.state.apply(snapshot)
        await self._app._apply_actions(actions)
        await self._app._resubscribe_events()
        await self._app._canvas.hydrate()
        footers = self._app.query(StatusFooter)
        if footers:
            footer = footers.first()
            footer.model_label = self._app.transport.model_label
            footer.reasoning_effort = self._app.transport.reasoning_effort
            footer.context_window = self._app.transport.context_window
        pretty_model = format_model_display_name(summary.model)
        await self._app._apply_actions(
            self._app.state.add_notice(
                f"Resumed session {summary.session_id[:8]} ({summary.message_count} msgs · {pretty_model})"
            )
        )
        self._app.query_one("#transcript", VerticalScroll).scroll_end(animate=False)

    async def open_tree_picker(self) -> None:
        try:
            turns = await self._app.transport.list_turns()
        except NotImplementedError:
            await self._app._apply_actions(
                self._app.state.add_notice("Turn tree is not supported on this transport", level="warning")
            )
            return
        if not turns:
            await self._app._apply_actions(
                self._app.state.add_notice("No user turns in this session yet", level="warning")
            )
            return
        options = [
            PickerOption(
                value=str(t.turn_index),
                label=f"Turn {t.turn_index + 1}: {t.preview}",
                detail="branch from here",
            )
            for t in turns
        ]
        self._app.query_one(InlinePickerPanel).open_picker(
            kind="tree",
            title="Fork from turn",
            options=options,
            placeholder="Filter turns… (Enter forks at selected turn)",
        )

    async def handle_picker_selected(self, message: PickerSelected) -> None:
        self._app.query_one(Composer).editor.focus()
        if message.kind == "history":
            # Insert at the cursor, preserving any draft and its undo history.
            self._app.query_one(Composer).editor.insert(message.value)
        elif message.kind == "model":
            await self.switch_model(message.value)
        elif message.kind == "effort":
            await self.set_reasoning_effort(message.value)
        elif message.kind == "resume":
            await self.perform_resume(message.value)
        elif message.kind == "tree":
            try:
                turn_idx = int(message.value)
                summary, snapshot = await self._app.transport.fork_session(turn_index=turn_idx)
                await self.apply_resumed_snapshot(summary, snapshot)
                await self._app._apply_actions(
                    self._app.state.add_notice(
                        f"Branched from Turn {turn_idx + 1} into session {summary.session_id[:8]}"
                    )
                )
            except Exception as exc:
                await self._app._apply_actions(
                    self._app.state.add_notice(f"Could not fork at turn: {exc}", level="error")
                )

    async def handle_picker_toggle_scope(self, message: PickerToggleScope) -> None:
        if message.kind == "resume":
            try:
                await self.open_resume_picker(all_workspaces=not self._resume_all_workspaces)
            except (HTTPError, OSError) as exc:
                await self._app._apply_actions(self._app.state.add_notice(str(exc), level="error"))
