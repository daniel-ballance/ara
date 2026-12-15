"""Pure AG-UI 1.0 Textual client (`AraTuiApp`) for `ara tui`.

Clear architectural split:
  - **Plugins** live in `ara-core` (`AraRuntime` / `transport`) and communicate
    exclusively over AG-UI 1.0 (A2UI surfaces, structured `StatusChip`s, commands).
  - **Customizations** live in `ara-tui` (`TuiCustomizations`: Textual themes and
    optional custom Textual A2UI component renderers from `.ara/tui/`).
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from textual import events, on
from textual.actions import SkipAction
from textual.app import App, ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.events import Click, MouseDown
from textual.theme import Theme
from textual.widget import Widget
from textual.widgets import Static, TextArea

from ara.core.protocol import PLUGINS_RELOADED_EVENT_NAME, RUNTIME_SETTINGS_EVENT_NAME
from ara.git_utils import detect_git_branch
from ara.telemetry import perf_enabled
from ara.themes import ThemePalette
from ara.tui import models as m
from ara.tui import widgets as w
from ara.tui.canvas_controller import CanvasController
from ara.tui.clipboard import ClipboardAttachment
from ara.tui.clipboard_controller import ClipboardController
from ara.tui.commands import (
    AraSlashCommandsProvider, WorkspaceFileProvider,
    execute_slash_command as _dispatch_slash_command,
)
from ara.tui.customizations import TuiCustomizations
from ara.tui.keymap import Keymap
from ara.tui.keymap_commands import KeymapActionsProvider
from ara.tui.keymap_controller import KeymapController, KeymapLoader
from ara.tui.launch import launch_tui
from ara.tui.perf_probe import TurnRenderPerf
from ara.tui.picker_controller import PickerController
from ara.tui.state import TranscriptState
from ara.tui.transport import AGUITransport, UnsubscribeFn
from ara.tui.transport.protocol import CanvasLayoutMode
from ara.tui.turn_controller import QueuedEntry, TurnController
from ara.tui.widgets.a2ui.capabilities import build_tui_capabilities, tui_custom_component_specs
from ara.tui.widgets.canvas_confirm import CanvasConfirmCard
from ara.tui.widgets.canvas_header import CanvasHeader
from ara.tui.widgets.footer import short_project_name

if TYPE_CHECKING:
    from pydantic_ai_harness.permissions import PermissionMode

__all__ = ["ARA_THEME", "AraTuiApp", "launch_tui"]
ARA_THEME = Theme(**ThemePalette().to_textual_kwargs(name="ara", dark=True))


class AraTuiApp(App[None], inherit_bindings=False):
    """Pi-inspired minimalist Textual client consuming AG-UI 1.0 streams from `ara-core`.

    `inherit_bindings=False` drops Textual's priority `ctrl+q` quit (and `ctrl+c` help) bindings;
    every shortcut is owned by the declarative keymap (`ara.tui.keymap`, `KeymapController`).
    """

    CSS_PATH = "theme.tcss"
    TITLE = "Ara"
    COMMANDS = App.COMMANDS | {AraSlashCommandsProvider, KeymapActionsProvider, WorkspaceFileProvider}
    BINDINGS = []

    def __init__(
        self, transport: AGUITransport, *, workspace_dir: Path | None = None,
        customizations: TuiCustomizations | None = None, expand_tools: bool = False,
        show_thinking: bool = False, permission_mode: PermissionMode = "auto",
        theme_name: str = "ara", initial_prompt: str | None = None,
        continue_session: bool = False, resume_session: str | None = None,
        keymap_loader: KeymapLoader | None = None, layout: CanvasLayoutMode = "auto",
    ) -> None:
        super().__init__()
        self.register_theme(ARA_THEME)
        self.transport = transport
        self.workspace_dir = (workspace_dir or Path.cwd()).resolve()
        self.customizations = (
            customizations if customizations is not None else TuiCustomizations.for_workspace(self.workspace_dir)
        )
        self._load_tui_customizations()

        self.state = TranscriptState()
        self._tools_expanded = expand_tools
        self._thinking_expanded = show_thinking
        self._permission_mode: PermissionMode = permission_mode
        self._theme_name = theme_name
        self._initial_prompt = initial_prompt
        self._continue_session = continue_session
        self._resume_session = resume_session

        self._widgets_by_id: dict[str, Widget] = {}
        self._unmounting = False
        self._unsubscribe_events: UnsubscribeFn | None = None
        self._active_interrupt_card: Widget | None = None
        self._welcome: w.WelcomeBlock | None = None

        self._turns = TurnController(self)
        self._pickers = PickerController(self)
        self._canvas = CanvasController(self, layout)
        self._clipboard_controller = ClipboardController(self)
        self._keys = KeymapController(self, loader=keymap_loader)

    # --- Controller forwarding properties ---

    @property
    def _active_run_task(self) -> asyncio.Task[None] | None: return self._turns.active_run_task
    @_active_run_task.setter
    def _active_run_task(self, value: asyncio.Task[None] | None) -> None: self._turns.active_run_task = value
    @property
    def _inline_shell_task(self) -> asyncio.Task[None] | None: return self._turns.inline_shell_task
    @_inline_shell_task.setter
    def _inline_shell_task(self, value: asyncio.Task[None] | None) -> None: self._turns.inline_shell_task = value
    @property
    def _pending_shell_context(self) -> list[str]: return self._turns.pending_shell_context
    @property
    def _queued_prompts(self) -> deque[QueuedEntry]: return self._turns.queued_prompts
    @property
    def _turn_render_perf(self) -> TurnRenderPerf | None: return self._turns.turn_render_perf
    @property
    def _canvas_open(self) -> bool: return self._canvas.canvas_open
    @property
    def _canvas_tile_widgets(self) -> dict[str, w.A2UISurfaceBlock]: return self._canvas.tile_widgets

    def _load_tui_customizations(self) -> None:
        self.customizations.reload()
        for theme in self.customizations.themes.values():
            self.register_theme(theme)

    def compose(self) -> ComposeResult:
        branch = detect_git_branch(self.workspace_dir)
        with VerticalScroll(id="transcript"):
            self._welcome = w.WelcomeBlock(
                agent_name=self.transport.agent_name,
                model_label=self.transport.model_label,
                branch=branch,
                cwd_label=short_project_name(self.workspace_dir),
                hints=self._keys.welcome_hints(),
            )
            yield self._welcome
        with Vertical(id="canvas-view", classes="hidden"):
            yield CanvasHeader()
            yield VerticalScroll(Static(
                "Canvas is empty. Ask Ara to create a tile, or pin a surface from Chat.", id="canvas-empty",
            ), id="canvas-pane")
        yield w.InlinePickerPanel()
        yield w.SuggestionPopup()
        yield w.ActivityBar()
        yield VerticalScroll(id="interrupt-host", classes="hidden")
        yield w.Composer()
        yield w.StatusFooter(
            workspace_dir=self.workspace_dir,
            model_label=self.transport.model_label,
            branch=branch,
            reasoning_effort=self.transport.reasoning_effort,
            context_window=self.transport.context_window,
            permission_mode=self._permission_mode,
        )
        yield w.ComposerContextMenu()

    def _resolve_theme_name(self, raw: str) -> str | None:
        cleaned = raw.strip()
        if not cleaned:
            return None
        if cleaned in self.available_themes:
            return cleaned
        parts = cleaned.split()
        if len(parts) == 2 and parts[1].lower() in ("dark", "light"):
            candidate = f"{parts[0]}-{parts[1].lower()}"
            if candidate in self.available_themes:
                return candidate
        prefer_dark = getattr(self.current_theme, "dark", True)
        for suffix in (("dark", "light") if prefer_dark else ("light", "dark")):
            candidate = f"{cleaned}-{suffix}"
            if candidate in self.available_themes:
                return candidate
        return None

    async def on_mount(self) -> None:
        self.state.active_thread_id = self.transport.thread_id
        self.customizations.apply_to_app(self)
        if (resolved_theme := self._resolve_theme_name(self._theme_name)) is not None:
            self.theme = resolved_theme
        transcript = self.query_one("#transcript", VerticalScroll)
        transcript.anchor()
        self.watch(transcript, "scroll_y", self._on_transcript_scroll_y)
        self._sync_composer_mode()

        await self.transport.start()
        await self.transport.sync_metadata()
        await self.sync_ui_capabilities()
        self._sync_metadata_chrome()
        await self._resubscribe_events()
        self._sync_status_chips_from_transport()

        if self._resume_session:
            await self._pickers.perform_resume(self._resume_session)
        elif self._continue_session:
            await self._pickers.perform_resume_latest()
        else:
            await self._canvas.hydrate()
        await self._canvas.layout.start()
        self.set_interval(1, self._canvas.tick)

        self.query_one(w.Composer).editor.focus()
        if self._initial_prompt:
            self.call_after_refresh(self._submit_user_input, self._initial_prompt)

    async def on_unmount(self) -> None:
        self._unmounting = True
        await self._canvas.close()
        self.customizations.unapply_from_app(self)
        await self._turns.cancel_extension_streams()
        if self._unsubscribe_events is not None:
            await self._unsubscribe_events()
            self._unsubscribe_events = None
        self._pickers.cancel_background_tasks()
        await self._turns.cancel_inline_shell()
        await self._cancel_active_run()
        await self.transport.aclose()

    def _sync_metadata_chrome(self) -> None:
        if self._welcome is not None:
            self._welcome.update_metadata(
                self.transport.agent_name, self.transport.model_label, self.transport.model_display_name
            )
        footer = self.query_one(w.StatusFooter)
        footer.model_label = self.transport.model_label
        footer.reasoning_effort = self.transport.reasoning_effort
        footer.context_window = self.transport.context_window
        if self.transport.is_remote:
            self._permission_mode = self.transport.permission_mode
            footer.permission_mode = self._permission_mode
        self._sync_composer_mode()

    async def _resubscribe_events(self) -> None:
        if self._unsubscribe_events is not None:
            await self._unsubscribe_events()
            self._unsubscribe_events = None
        thread = self.transport.thread_id
        self._unsubscribe_events = self.transport.subscribe_events(
            partial(self._on_background_event, thread_id=thread), self._on_background_wakeup,
        )

    def _on_background_event(self, event: Any, *, thread_id: str | None = None) -> None:
        thread = thread_id or self.transport.thread_id

        async def _deliver() -> None:
            if self._unmounting or thread != self.state.active_thread_id:
                return
            if await self._canvas.handle_event(event):
                return
            ev_name = getattr(event, "name", None)
            if ev_name == RUNTIME_SETTINGS_EVENT_NAME:
                if self.transport.is_remote:
                    self.transport.apply_runtime_settings(event.value)
                    self._permission_mode = self.transport.permission_mode
                    footer = self.query_one(w.StatusFooter)
                    footer.permission_mode = self._permission_mode
                    footer.reasoning_effort = self.transport.reasoning_effort
                    self._sync_composer_mode()
                return
            if ev_name == PLUGINS_RELOADED_EVENT_NAME:
                try:
                    await self.transport.sync_metadata()
                except Exception:
                    pass
                self.customizations.reload()
                self.customizations.apply_to_app(self)
                await self.sync_ui_capabilities()
                self._sync_status_chips_from_transport()
                return
            actions = self.state.apply(event)
            if actions:
                await self._dismiss_welcome()
                await self._apply_actions(actions)

        if not self._unmounting:
            self.call_later(_deliver)

    def _on_background_wakeup(self, prompt: str) -> None:
        if not self._unmounting:
            self.call_later(self._submit_user_input, prompt)

    async def sync_ui_capabilities(self) -> None:
        reg = getattr(self.transport, "register_ui_capabilities", None)
        if not callable(reg):
            return
        try:
            caps = build_tui_capabilities(self._canvas.presence.client_id, self.customizations)
            await reg(caps.model_dump(mode="json", by_alias=True, exclude_none=True))
        except Exception:
            pass

    def _sync_composer_mode(self) -> None:
        if not (composers := self.query(w.Composer)):
            return
        if isinstance(self._active_interrupt_card, w.AskUserCard):
            mode: Literal["idle", "running", "approval", "question"] = "question"
        elif self._active_interrupt_card is not None:
            mode = "approval"
        else:
            mode = "running" if self.state.is_running else "idle"
        composers.first().set_mode(mode, permission_mode=self._permission_mode)

    def _set_running_chrome(self, running: bool) -> None:
        if bars := self.query(w.ActivityBar):
            bars.first().running = running
        self._sync_composer_mode()

    def _reset_usage(self) -> None:
        self.state.usage = type(self.state.usage)()
        self.query_one(w.StatusFooter).usage = self.state.usage.model_copy()

    async def _dismiss_welcome(self) -> None:
        if self._welcome is not None:
            await self._welcome.remove()
            self._welcome = None

    def _on_transcript_scroll_y(self, _value: float) -> None:
        transcript = self.query_one("#transcript", VerticalScroll)
        at_bottom = transcript.scroll_y >= max(0.0, transcript.max_scroll_y - 2.0)
        if bars := self.query(w.ActivityBar):
            bars.first().scrolled_up = not at_bottom and transcript.max_scroll_y > 0

    @on(Click, "#jump-latest")
    def _jump_to_latest(self) -> None:
        transcript = self.query_one("#transcript", VerticalScroll)
        transcript.scroll_end(animate=False)
        transcript.anchor()
        if bars := self.query(w.ActivityBar):
            bars.first().scrolled_up = False

    def insert_file_reference(self, rel_path: str) -> None: self.query_one(w.Composer).insert_text(f"@{rel_path} ")
    def core_commands(self) -> list[Any]: return list(self.transport.list_commands())
    def workspace_files(self) -> list[str]: return self._pickers.workspace_files()
    def _sync_footer_chips(self, footer: w.StatusFooter | None = None) -> None: self._canvas.sync_footer_chips(footer)
    def _sync_status_chips_from_transport(self) -> None:
        chips = tuple(self.transport.status_chips())
        self.state.status_chips = chips
        self._canvas.base_status_chips = chips
        self._canvas.sync_footer_chips()

    @property
    def _is_busy(self) -> bool:
        return self._turns.run_active or self._active_interrupt_card is not None or self._turns.inline_shell_running

    # --- Event Handlers Delegated to Controllers ---

    @on(TextArea.Changed, "#composer-input")
    def _on_composer_changed(self, event: TextArea.Changed) -> None:
        if isinstance(event.text_area, w.PromptTextArea):
            self._pickers.refresh_suggestions(event.text_area)
    @on(TextArea.SelectionChanged, "#composer-input")
    def _on_composer_selection_changed(self, event: TextArea.SelectionChanged) -> None:
        if isinstance(event.text_area, w.PromptTextArea):
            self._pickers.refresh_suggestions(event.text_area)
    @on(w.ComposerKeyNavigation)
    async def _on_composer_key_nav(self, message: w.ComposerKeyNavigation) -> None:
        await self._pickers.handle_composer_key_nav(message)
    async def on_prompt_submitted(self, message: w.PromptSubmitted) -> None:
        submitted = time.monotonic() if perf_enabled() else None
        self._pickers.hide_suggestions()
        self._clipboard_controller.close_context_menu()
        await self._submit_user_input(
            message.text, mode=message.mode, attachments=message.attachments, submitted=submitted
        )
    def on_mouse_down(self, event: MouseDown) -> None: self._clipboard_controller.handle_mouse_down(event)
    @on(w.ComposerContextMenuRequested)
    def _on_context_menu_requested(self, message: w.ComposerContextMenuRequested) -> None:
        self._clipboard_controller.open_context_menu(message.screen_x, message.screen_y)
    @on(w.ContextMenuActionSelected)
    async def _on_context_menu_action(self, message: w.ContextMenuActionSelected) -> None:
        await self._clipboard_controller.handle_context_menu_action(message)
    @on(w.ClipboardPasteRequested)
    async def _on_clipboard_paste_requested(self, message: w.ClipboardPasteRequested) -> None:
        await self._clipboard_controller.paste_from_system_clipboard(allow_text_fallback=message.allow_text_fallback)
    @on(w.FilesPasted)
    async def _on_files_pasted(self, message: w.FilesPasted) -> None:
        await self._clipboard_controller.handle_files_pasted(message)
    @on(w.A2UIPinRequested)
    async def _handle_a2ui_pin(self, message: w.A2UIPinRequested) -> None:
        await self._canvas.handle_pin(message.instance_id)
    @on(w.A2UICanvasControlRequested)
    async def _handle_a2ui_canvas_control(self, message: w.A2UICanvasControlRequested) -> None:
        await self._canvas.handle_canvas_control(message)
    @on(w.A2UIActionTriggered)
    async def _handle_a2ui_action(self, message: w.A2UIActionTriggered) -> None:
        await self._canvas.handle_a2ui_action(message)
    @on(w.PickerSelected)
    async def _on_picker_selected(self, message: w.PickerSelected) -> None:
        if message.kind == "canvas-page":
            await self._canvas.show_page(message.value)
            self.query_one(w.Composer).editor.focus()
        else:
            await self._pickers.handle_picker_selected(message)

    @on(CanvasConfirmCard.Decided)
    async def _on_canvas_confirm_decided(self, message: CanvasConfirmCard.Decided) -> None:
        await self._canvas.actions.decide(message)

    @on(CanvasHeader.PageSelected)
    async def _on_canvas_page_selected(self, message: CanvasHeader.PageSelected) -> None:
        await self._canvas.show_page(message.page_id)

    @on(events.DescendantFocus)
    @on(events.DescendantBlur)
    def _on_canvas_focus_changed(self) -> None:
        self.call_later(self._canvas.update_viewport)
        self.call_later(self._canvas.follow_deferred)
    @on(w.PickerCancelled)
    def _on_picker_cancelled(self, _message: w.PickerCancelled) -> None:
        self.query_one(w.Composer).editor.focus()
    @on(w.PickerToggleScope)
    async def _on_picker_toggle_scope(self, message: w.PickerToggleScope) -> None:
        await self._pickers.handle_picker_toggle_scope(message)
    async def on_approval_submitted(self, message: w.ApprovalSubmitted) -> None:
        await self._turns.handle_approval_submitted(message)
    async def on_ask_user_submitted(self, message: w.AskUserSubmitted) -> None:
        await self._turns.handle_ask_user_submitted(message)

    # --- Turn Forwarding Hooks ---

    async def _submit_user_input(
        self, text: str, *, mode: Literal["steer", "followUp"] = "followUp",
        attachments: list[ClipboardAttachment] | None = None, submitted: float | None = None,
    ) -> None:
        await self._turns.submit_user_input(text, mode=mode, attachments=attachments, submitted=submitted)
    async def _run_inline_shell(self, raw_cmd: str, *, inject_context: bool) -> None:
        await self._turns.run_inline_shell(raw_cmd, inject_context=inject_context)
    async def _cancel_active_run(self) -> None: await self._turns.cancel_active_run()
    async def _drain_queue_if_ready(self) -> None: await self._turns.drain_queue_if_ready()
    def _record_turn_refresh(self, perf: TurnRenderPerf) -> None: self._turns.perf.record_refresh(perf)
    def _spawn_extension_stream(self, stream_factory: Callable[[], Any], *, label: str) -> None:
        self._turns.spawn_extension_stream(stream_factory, label=label)
    async def execute_slash_command(self, raw: str) -> None: await _dispatch_slash_command(self, raw)

    # --- Transcript Action Application & Widget Factory ---

    async def _apply_actions(self, actions: list[m.UIAction]) -> None:
        if not self.is_running:
            return
        transcripts, footers = self.query("#transcript"), self.query(w.StatusFooter)
        if not transcripts or not footers:
            return
        transcript = cast(VerticalScroll, transcripts.first())
        footer = footers.first()

        for action in actions:
            match action:
                case m.AppendItemAction(item=item, before_item_id=before_item_id):
                    widget = self._make_widget(item)
                    self._widgets_by_id[item.id] = widget
                    if (
                        isinstance(widget, w.AssistantMarkdownBlock)
                        and isinstance(item, m.AssistantMessageItem)
                        and not item.done
                    ):
                        self._turns.track_markdown(widget)
                    before = self._widgets_by_id.get(before_item_id) if before_item_id else None
                    await transcript.mount(widget, before=before)

                case m.UpdateItemAction(item_id=item_id, item=item, delta=delta, done=done, render_body=render_body):
                    widget = self._widgets_by_id.get(item_id)
                    match (widget, item):
                        case (w.AssistantMarkdownBlock(), _):
                            if delta:
                                await widget.push_delta(delta)
                            if done:
                                await widget.finish()
                                self._turns.untrack_markdown(widget)
                        case (w.ToolCallBlock(), m.ToolCallItem()):
                            widget.refresh_from_item(item, render_body=render_body)
                        case (w.ReasoningBlock(), m.ReasoningItem()):
                            widget.refresh_from_item(item)
                        case (w.McpAppBlock(), m.McpAppItem()):
                            widget.refresh_from_item(item)
                        case (w.A2UISurfaceBlock(), m.A2UISurfaceItem()):
                            await widget.refresh_from_item(
                                item,
                                custom_renderers=self.customizations.a2ui_components,
                                custom_specs=tui_custom_component_specs(self.customizations),
                            )

                case m.RemoveItemAction(item_id=item_id):
                    if (widget := self._widgets_by_id.pop(item_id, None)) is not None:
                        if isinstance(widget, w.AssistantMarkdownBlock):
                            self._turns.untrack_markdown(widget)
                        await widget.remove()

                case m.RunStateChangedAction(running=running):
                    self._set_running_chrome(running)
                case m.UsageUpdatedAction(usage=usage):
                    footer.usage = usage
                case m.StatusChipsUpdatedAction(chips=chips):
                    self._canvas.base_status_chips = chips
                    self._canvas.sync_footer_chips(footer)
                case m.CanvasUpdatedAction():
                    await self._canvas.handle_canvas_updated(action, footer)
                case m.InterruptRequestedAction(interrupts=interrupts):
                    await self._mount_interrupt_card(w.ApprovalCard(interrupts))
                case m.AskUserResolvedAction():
                    if await self.remove_turn_card():
                        self.query_one(w.Composer).editor.focus()
                case m.AskUserRequestedAction(prompt=prompt):
                    if prompt.approval_tool:
                        detail = prompt.questions[0].question.strip() if prompt.questions else ""
                        intr = m.InterruptPrompt(
                            id=prompt.request_id,
                            reason=prompt.approval_tool,
                            message=detail or "Approval details unavailable.",
                        )
                        await self._mount_interrupt_card(w.ApprovalCard([intr], inline=True, can_approve=bool(detail)))
                    else:
                        await self._mount_interrupt_card(w.AskUserCard(prompt))
                case m.ClearTranscriptAction(keep_active_card=keep_active_card):
                    for child in list(transcript.children):
                        await child.remove()
                    self._widgets_by_id.clear()
                    self._turns.clear_tracked_markdown()
                    self._welcome = None
                    if not keep_active_card:
                        await self._remove_active_card()

    def _make_widget(self, item: m.TranscriptItem) -> Widget:
        match item:
            case m.UserPromptItem():
                return w.UserPromptBlock(item)
            case m.AssistantMessageItem():
                if (perf := self._turns.turn_render_perf) is not None:
                    return w.AssistantMarkdownBlock(
                        item,
                        on_update_start=partial(self._turns.perf.markdown_update_start, perf),
                        on_update_complete=partial(self._turns.perf.markdown_update_complete, perf),
                    )
                return w.AssistantMarkdownBlock(item)
            case m.ReasoningItem():
                return w.ReasoningBlock(item, expanded=self._thinking_expanded)
            case m.ToolCallItem():
                return w.ToolCallBlock(item, expanded=self._tools_expanded)
            case m.McpAppItem():
                return w.McpAppBlock(item, expanded=False)
            case m.A2UISurfaceItem():
                return w.A2UISurfaceBlock(
                    item,
                    custom_renderers=self.customizations.a2ui_components,
                    custom_specs=tui_custom_component_specs(self.customizations),
                )
            case m.NoticeItem():
                return w.NoticeBlock(item)

    async def show_inline_surface_result(self, instance_id: str, model: dict[str, Any]) -> None:
        if isinstance(widget := self._widgets_by_id.get(instance_id), w.A2UISurfaceBlock):
            await widget.show_inline_result(model)

    async def _mount_interrupt_card(self, card: Widget) -> None:
        host = self.query_one("#interrupt-host", VerticalScroll)
        await self._remove_active_card()
        self._active_interrupt_card = card
        host.remove_class("hidden")
        await host.mount(card)
        self._sync_composer_mode()

    async def remove_turn_card(self) -> bool:
        if isinstance(self._active_interrupt_card, (w.ApprovalCard, w.AskUserCard)):
            await self._remove_active_card()
            return True
        return False

    async def _remove_active_card(self) -> None:
        if self._active_interrupt_card is not None:
            card = self._active_interrupt_card
            self._active_interrupt_card = None
            self._canvas.actions.forget_card(card)
            await card.remove()
            if self._active_interrupt_card is None and (hosts := self.query("#interrupt-host")):
                hosts.first().add_class("hidden")
            self._sync_composer_mode()
            self.call_later(self._canvas.follow_deferred)

    # --- Keybinding Actions ---

    def action_toggle_tools(self) -> None:
        self._tools_expanded = not self._tools_expanded
        for widget in self._widgets_by_id.values():
            if isinstance(widget, w.ToolCallBlock):
                widget.set_expanded(self._tools_expanded)

    def action_toggle_thinking(self) -> None:
        self._thinking_expanded = not self._thinking_expanded
        for widget in self._widgets_by_id.values():
            if isinstance(widget, w.ReasoningBlock):
                widget.set_expanded(self._thinking_expanded)

    async def action_toggle_canvas(self) -> None: await self._canvas.toggle_canvas()
    async def action_clear_view(self) -> None:
        await self._apply_actions(self.state.clear(keep_pending=True, keep_active_text=True))

    async def action_canvas_follow_toggle(self) -> None:
        await self._canvas.set_follow(not self._canvas.follow_agent)
        self.notify(f"Canvas follow: {'on' if self._canvas.follow_agent else 'off'}", timeout=1.5)

    async def action_canvas_layout_cycle(self) -> None:
        await self._canvas.layout.cycle()
        self.notify(f"Canvas layout: {self._canvas.layout_mode}", timeout=1.5)

    def action_command_palette(self) -> None:
        # Textual's auto-added priority palette binding defers to the keymap (`app.palette`).
        raise SkipAction()

    def open_command_palette(self) -> None: super().action_command_palette()

    # --- Keymap ---

    async def on_event(self, event: events.Event) -> None:
        if isinstance(event, events.Key) and not event.is_forwarded and await self._keys.dispatch(event):
            return
        await super().on_event(event)

    @property
    def keymap(self) -> Keymap: return self._keys.keymap
    def key_hint(self, action_id: str, fallback: str = "") -> str: return self._keys.keymap.hint(action_id, fallback=fallback)
    async def run_keymap_action(self, action_id: str) -> bool: return await self._keys.run(action_id, "palette")
    def apply_keybindings(self, entries: Sequence[tuple[str, str, str]]) -> list[str]:
        """Rebuild the keymap from customization `KEYBINDINGS` + `[tui.keymap]` (called by `TuiCustomizations`)."""
        return [] if self._unmounting else self._keys.rebuild(entries)
