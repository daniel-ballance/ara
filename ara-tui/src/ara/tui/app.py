"""Pure AG-UI 1.0 Textual client (`AraTuiApp`) and CLI launcher (`launch_tui`) for `ara tui`.

Clear architectural split:
  - **Plugins** live in `ara-core` (`AraRuntime` / `transport`) and communicate
    exclusively over AG-UI 1.0 (A2UI surfaces, structured `StatusChip`s, commands).
  - **Customizations** live in `ara-tui` (`TuiCustomizations`: Textual themes and
    optional custom Textual A2UI component renderers from `.ara/tui/`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

if TYPE_CHECKING:
    from pydantic_ai_harness.permissions import PermissionMode
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.containers import VerticalScroll
from textual.events import Click, MouseDown
from textual.theme import Theme
from textual.widget import Widget
from textual.widgets import Input, Markdown, Static, TextArea

from ara.settings import get_settings, load_dotenv_into_environ
from ara.telemetry import (
    configure_telemetry,
    current_trace_id,
    log_event,
    perf_enabled,
    read_recent_logs,
    record_span_cancelled,
    record_span_error,
    record_span_input,
    record_span_ok,
    record_span_output,
    reset_thread_id_context,
    set_thread_id_context,
    shutdown_telemetry,
    start_active_span,
    telemetry_status,
)
from ag_ui.core import CustomEvent
from httpx2 import HTTPError
from rich.markup import escape

from ara.core import StatusChip, format_reasoning_effort, normalize_reasoning_effort
from ara.core.attachments import MAX_ATTACHMENTS_PER_MESSAGE, UserMessageContent, extract_text_from_content
from ara.providers import format_model_display_name
from ara.tui.clipboard import (
    ClipboardAttachment,
    build_tui_prompt_payload,
    load_attachment_from_path,
    read_system_clipboard_async,
)
from ara.tui.customizations import TuiCustomizations
from ara.tui.models import (
    A2UISurfaceItem,
    AppendItemAction,
    AskUserRequestedAction,
    AskUserResolvedAction,
    AssistantMessageItem,
    CanvasUpdatedAction,
    ClearTranscriptAction,
    InterruptDecision,
    InterruptPrompt,
    InterruptRequestedAction,
    McpAppItem,
    NoticeItem,
    ReasoningItem,
    RemoveItemAction,
    RunStateChangedAction,
    StatusChipsUpdatedAction,
    ToolCallItem,
    TranscriptItem,
    UIAction,
    UpdateItemAction,
    UsageUpdatedAction,
    UserAttachmentSummary,
    UserPromptItem,
)
from ara.tui.state import TranscriptState
from ara.tui.transport import AGUITransport, HttpAGUITransport, InProcessAGUITransport
from ara.tui.widgets import (
    A2UIActionTriggered,
    A2UICanvasControlRequested,
    A2UIPinRequested,
    A2UISurfaceBlock,
    ActivityBar,
    ApprovalCard,
    ApprovalSubmitted,
    AskUserCard,
    AskUserSubmitted,
    AssistantMarkdownBlock,
    ClipboardPasteRequested,
    Composer,
    ComposerContextMenu,
    ComposerContextMenuRequested,
    ComposerKeyNavigation,
    ContextMenuActionSelected,
    CycleEffortRequested,
    FilesPasted,
    InlinePickerPanel,
    McpAppBlock,
    NoticeBlock,
    OpenExternalEditorRequested,
    PickerCancelled,
    PickerOption,
    PickerSelected,
    PickerToggleScope,
    PromptSubmitted,
    ReasoningBlock,
    StatusFooter,
    SuggestionItem,
    SuggestionPopup,
    ToolCallBlock,
    UserPromptBlock,
    WelcomeBlock,
    WithdrawQueuedRequested,
)
from ara.tui.widgets.footer import detect_git_branch, short_project_name

logger = logging.getLogger("ara.tui.app")


@dataclass(slots=True)
class _TurnRenderPerf:
    submitted: float
    queue_wait_ms: float
    run_id: str | None = None
    first_event: float | None = None
    last_event: float | None = None
    event_count: int = 0
    first_visible_text_ms: float | None = None
    first_text_widget: Markdown | None = None
    first_text_checked: bool = False
    markdown_update_count: int = 0
    markdown_update_total_ms: float = 0
    markdown_update_max_ms: float = 0
    action_batch_max_ms: float = 0
    refresh_wait_max_ms: float = 0
    refresh_stall_count: int = 0
    refresh_since: float | None = None
    pending_markdown: int = 0
    refresh_done: asyncio.Event = field(default_factory=asyncio.Event)
    cancel_requested: bool = False

    def record_event(self, event: object) -> None:
        now = time.monotonic()
        if self.first_event is None:
            self.first_event = now
        self.last_event = now
        self.event_count += 1
        if self.run_id is None:
            self.run_id = getattr(event, "run_id", None)

    def fields(self) -> dict[str, int | float]:
        stream_ms = (
            (self.last_event - self.first_event) * 1000
            if self.first_event is not None and self.last_event is not None else 0.0
        )
        values = {
            "queue_wait_ms": self.queue_wait_ms,
            "event_count": self.event_count,
            "stream_elapsed_ms": stream_ms,
            "markdown_update_count": self.markdown_update_count,
            "markdown_update_total_ms": self.markdown_update_total_ms,
            "markdown_update_max_ms": self.markdown_update_max_ms,
            "action_batch_max_ms": self.action_batch_max_ms,
            "refresh_wait_max_ms": self.refresh_wait_max_ms,
            "refresh_stall_count": self.refresh_stall_count,
        }
        if self.first_visible_text_ms is not None:
            values["first_visible_text_ms"] = self.first_visible_text_ms
        if self.event_count >= 2 and stream_ms > 0:
            values["events_per_s"] = self.event_count * 1000 / stream_ms
        return values

ARA_THEME = Theme(
    name="ara",
    dark=True,
    background="#0e0f11",
    surface="#16181c",
    panel="#23262d",
    foreground="#d6d8dc",
    primary="#8aa4c8",
    accent="#d9a35c",
    success="#7fb685",
    warning="#d9a35c",
    error="#d7706f",
)

_SLASH_HELP = """\
Commands:
  /help                        Show this help
  /model [provider:name]       Open interactive model picker or switch model directly
  /effort [level]              Set reasoning effort (default|none|minimal|low|medium|high|extra|max)
  /resume [id]                 Open session picker or resume a saved session by ID/prefix
  /fork [title]                Branch current conversation into a new persisted session
  /tree                        Browse turns and fork from any earlier point
  /compact [focus]             Manually compact conversation history on idle thread
  /export [file]               Export transcript as self-contained HTML or JSONL
  /sessions [--all] [query]    List/search saved sessions for this workspace
  /clear                       Cancel active run, clear transcript, start fresh session
  /mode [full|auto|read-only]  Change permission mode (local or remote ara serve)
  /theme [name]                List available themes or switch active TUI theme
  /tools                       Toggle expanded/collapsed tool blocks (Ctrl+O)
  /thinking                    Toggle expanded/collapsed thinking blocks (Ctrl+T)
  /plugins                     List core plugins, prompt templates & TUI customizations
  /reload                      Hot-reload core plugins (.ara/plugins/) & TUI customizations (.ara/tui/)
  /trace                       Show last turn trace ID and OTel viewer URL
  /logs [n]                    Show recent correlated JSONL logs (default 15)
  /copy                        Copy last assistant response to clipboard
  /quit                        Exit Ara TUI

Shell Escape:
  !cmd                         Run shell command and attach output to next turn context
  !!cmd                        Run shell command display-only (not injected into context)

Keys:
  / or @ in composer           Live autocomplete for slash commands & workspace files
  Enter                        Submit prompt (or steer mid-run while running)
  Ctrl+V / Cmd+V / Right-click Paste screenshots, files, or text from clipboard
  Ctrl+Q / Alt+Enter           Queue follow-up prompt after current turn finishes
  Alt+Up                       Recall last queued prompt back into composer
  Shift+Tab                    Cycle reasoning effort level
  Ctrl+G                       Open current prompt in external $EDITOR
  Ctrl+J (or Shift+Enter)      Insert newline
  Escape                       Dismiss picker/popup, cancel run, or dismiss approval card
  Ctrl+O                       Expand / collapse tool output blocks
  Ctrl+T                       Expand / collapse thinking blocks
  Ctrl+L                       Clear visual transcript (keeps history & active cards)
  Ctrl+P                       Command palette (slash commands + @file picker)
  Ctrl+C                       Copy selection, cancel run, clear composer, or quit (2x)"""

_VALID_PERMISSION_MODES: tuple[PermissionMode, ...] = ("full", "auto", "read-only")
_EFFORT_CYCLE: tuple[str | None, ...] = (None, "none", "low", "medium", "high", "xhigh", "max")

_BUILTIN_SLASH_COMMANDS: tuple[tuple[str, str], ...] = (
    ("/model", "Open interactive model picker (or /model <provider:name>)"),
    ("/effort", "Open reasoning effort picker (or /effort <default|none|minimal|low|medium|high|extra|max>)"),
    ("/resume", "Open saved session picker (or /resume <id>)"),
    ("/fork", "Branch current conversation into a new session (/fork [title])"),
    ("/tree", "Browse user turns and fork from any earlier turn"),
    ("/compact", "Manually compact conversation history (/compact [focus])"),
    ("/export", "Export transcript as self-contained HTML or JSONL (/export [file])"),
    ("/sessions", "List or search saved sessions (/sessions [--all] [query])"),
    ("/help", "Show keybindings and slash commands"),
    ("/clear", "Clear transcript and start a fresh session"),
    ("/tools", "Toggle expanded/collapsed tool output (Ctrl+O)"),
    ("/thinking", "Toggle expanded/collapsed thinking blocks (Ctrl+T)"),
    ("/theme", "List or switch TUI themes"),
    ("/plugins", "List core plugins, prompts, and TUI customizations"),
    ("/reload", "Hot-reload core plugins and TUI customizations"),
    ("/trace", "Show last turn trace ID and OTel viewer URL"),
    ("/logs", "Show recent unified JSONL log entries"),
    ("/copy", "Copy last assistant response to clipboard"),
    ("/mode", "Show permission mode (/mode [mode])"),
    ("/mode auto", "Permission mode: ask only on risky commands"),
    ("/mode full", "Permission mode: run all tools without asking"),
    ("/mode read-only", "Permission mode: ask before every write or shell command"),
    ("/quit", "Exit Ara TUI"),
)


class _AraSlashCommandsProvider(Provider):
    """Command palette provider merging built-in TUI commands and `ara-core` plugin commands."""

    _COMMANDS = _BUILTIN_SLASH_COMMANDS

    def _all_commands(self, app: AraTuiApp) -> list[tuple[str, str]]:
        combined = list(self._COMMANDS)
        for spec in app.core_commands():
            combined.append((spec.name, spec.description))
        return combined

    async def discover(self) -> Hits:
        app = cast(AraTuiApp, self.app)
        for cmd, desc in self._all_commands(app):
            yield DiscoveryHit(cmd, partial(app.execute_slash_command, cmd), help=escape(desc))

    async def search(self, query: str) -> Hits:
        app = cast(AraTuiApp, self.app)
        matcher = self.matcher(query)
        for cmd, desc in self._all_commands(app):
            score = matcher.match(f"{cmd} {desc}")
            if score > 0:
                yield Hit(
                    score,
                    matcher.highlight(cmd),
                    partial(app.execute_slash_command, cmd),
                    help=escape(desc),
                )


class _WorkspaceFileProvider(Provider):
    """Command palette provider to insert `@path` file references from the workspace."""

    async def search(self, query: str) -> Hits:
        app = cast(AraTuiApp, self.app)
        cleaned = query.lstrip("@").strip()
        if not cleaned:
            return
        matcher = self.matcher(cleaned)
        count = 0
        for rel in app.workspace_files():
            score = matcher.match(rel)
            if score > 0:
                yield Hit(
                    score,
                    matcher.highlight(f"@{rel}"),
                    partial(app.insert_file_reference, rel),
                    help="Insert file path into composer",
                )
                count += 1
                if count >= 25:
                    break


class AraTuiApp(App[None]):
    """Pi-inspired minimalist Textual client consuming AG-UI 1.0 streams from `ara-core`."""

    CSS_PATH = "theme.tcss"
    TITLE = "Ara"
    COMMANDS = App.COMMANDS | {_AraSlashCommandsProvider, _WorkspaceFileProvider}

    BINDINGS = [
        Binding("ctrl+o", "toggle_tools", "Tools", show=False),
        Binding("ctrl+t", "toggle_thinking", "Thinking", show=False),
        Binding("ctrl+g", "toggle_canvas", "Canvas", show=False),
        Binding("ctrl+l", "clear_view", "Clear View", show=False),
        Binding("ctrl+c", "smart_interrupt", "Interrupt", show=False),
        Binding("escape", "cancel_run", "Cancel", show=False),
    ]

    def __init__(
        self,
        transport: AGUITransport,
        *,
        workspace_dir: Path | None = None,
        customizations: TuiCustomizations | None = None,
        expand_tools: bool = False,
        show_thinking: bool = False,
        permission_mode: PermissionMode = "auto",
        theme_name: str = "ara",
        initial_prompt: str | None = None,
        continue_session: bool = False,
        resume_session: str | None = None,
    ) -> None:
        super().__init__()
        self.register_theme(ARA_THEME)
        self.transport = transport
        self.workspace_dir = (workspace_dir or Path.cwd()).resolve()
        self.customizations = (
            customizations
            if customizations is not None
            else TuiCustomizations.for_workspace(self.workspace_dir)
        )
        self._load_tui_customizations()

        self.state = TranscriptState()
        self._tools_expanded = expand_tools
        self._thinking_expanded = show_thinking
        self._canvas_open = False
        self._canvas_refresh_lock = asyncio.Lock()
        self._canvas_tile_widgets: dict[str, A2UISurfaceBlock] = {}
        self._canvas_tile_items: dict[str, A2UISurfaceItem] = {}
        self._base_status_chips: tuple[StatusChip, ...] = ()
        self._permission_mode: PermissionMode = permission_mode
        self._theme_name = theme_name
        self._initial_prompt = initial_prompt
        self._continue_session = continue_session
        self._resume_session = resume_session

        self._widgets_by_id: dict[str, Widget] = {}
        self._queued_prompts: deque[
            tuple[str, float | None] | tuple[str, list[ClipboardAttachment], float | None]
        ] = deque()
        self._turn_render_perf: _TurnRenderPerf | None = None
        self._unmounting = False
        self._pending_shell_context: list[str] = []
        self._inline_shell_task: asyncio.Task[None] | None = None
        self._active_run_task: asyncio.Task[None] | None = None
        self._model_discovery_task: asyncio.Task[None] | None = None
        self._bg_events_task: asyncio.Task[None] | None = None
        self._ext_stream_tasks: set[asyncio.Task[None]] = set()
        self._active_interrupt_card: Widget | None = None
        self._welcome: WelcomeBlock | None = None
        self._last_ctrl_c_at: float = 0.0
        self._cached_files: list[str] | None = None
        self._cached_models: list[Any] | None = None
        self._resume_all_workspaces: bool = False
        self._last_trace_id: str | None = None

    def _load_tui_customizations(self) -> None:
        self.customizations.reload()
        for theme in self.customizations.themes.values():
            self.register_theme(theme)

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="transcript"):
            self._welcome = WelcomeBlock(
                agent_name=getattr(self.transport, "agent_name", None),
                model_label=self.transport.model_label,
                branch=detect_git_branch(self.workspace_dir),
                cwd_label=short_project_name(self.workspace_dir),
            )
            yield self._welcome
        yield VerticalScroll(Static(classes="canvas-header"), id="canvas-pane", classes="hidden")
        yield InlinePickerPanel()
        yield SuggestionPopup()
        yield ActivityBar()
        yield Composer()
        yield StatusFooter(
            workspace_dir=self.workspace_dir,
            model_label=self.transport.model_label,
            reasoning_effort=getattr(self.transport, "reasoning_effort", None),
            context_window=self.transport.context_window,
            permission_mode=self._permission_mode,
        )
        yield ComposerContextMenu()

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
        order = ("dark", "light") if prefer_dark else ("light", "dark")
        for suffix in order:
            candidate = f"{cleaned}-{suffix}"
            if candidate in self.available_themes:
                return candidate
        return None

    async def on_mount(self) -> None:
        self.state.active_thread_id = self.transport.thread_id
        self.customizations.apply_to_app(self)
        resolved_theme = self._resolve_theme_name(self._theme_name)
        if resolved_theme is not None:
            self.theme = resolved_theme
        transcript = self.query_one("#transcript", VerticalScroll)
        transcript.anchor()
        self.watch(transcript, "scroll_y", self._on_transcript_scroll_y)
        self._sync_composer_mode()
        start_fn = getattr(self.transport, "start", None)
        if callable(start_fn):
            await start_fn()
        if isinstance(self.transport, HttpAGUITransport):
            await self.transport.sync_metadata()
            if self._welcome is not None:
                self._welcome.update_metadata(
                    self.transport.agent_name,
                    self.transport.model_label,
                    self.transport.model_display_name,
                )
            footer = self.query_one(StatusFooter)
            footer.model_label = self.transport.model_label
            footer.reasoning_effort = self.transport.reasoning_effort
            footer.context_window = self.transport.context_window
            footer.permission_mode = self.transport.permission_mode
            self._permission_mode = self.transport.permission_mode
            self._sync_composer_mode()
            self._bg_events_task = asyncio.create_task(
                self._listen_remote_background_events(self.transport),
                name="ara-tui-remote-events",
            )
        elif isinstance(self.transport, InProcessAGUITransport):
            self.transport.runtime.add_event_listener(self._on_background_event)
            self.transport.runtime.add_wakeup_listener(self._on_background_wakeup)
        self._sync_status_chips_from_transport()

        if self._resume_session:
            await self._perform_resume(self._resume_session)
        elif self._continue_session:
            await self._perform_resume_latest()

        self.query_one(Composer).editor.focus()
        if self._initial_prompt:
            self.call_after_refresh(self._submit_user_input, self._initial_prompt)

    async def on_unmount(self) -> None:
        self._unmounting = True
        self.customizations.unapply_from_app(self)
        for task in list(self._ext_stream_tasks):
            if not task.done():
                task.cancel()
        if self._ext_stream_tasks:
            await asyncio.gather(*list(self._ext_stream_tasks), return_exceptions=True)
            self._ext_stream_tasks.clear()
        if self._bg_events_task is not None and not self._bg_events_task.done():
            self._bg_events_task.cancel()
            try:
                await self._bg_events_task
            except asyncio.CancelledError:
                pass
        if self._model_discovery_task is not None and not self._model_discovery_task.done():
            self._model_discovery_task.cancel()
        await self._cancel_inline_shell()
        await self._cancel_active_run()
        await self.transport.aclose()

    async def _restart_remote_background_events(self) -> None:
        if not isinstance(self.transport, HttpAGUITransport):
            return
        if self._bg_events_task is not None and not self._bg_events_task.done():
            self._bg_events_task.cancel()
            try:
                await self._bg_events_task
            except asyncio.CancelledError:
                pass
        self._bg_events_task = asyncio.create_task(
            self._listen_remote_background_events(self.transport),
            name="ara-tui-remote-events",
        )

    async def _listen_remote_background_events(self, transport: HttpAGUITransport) -> None:
        """Consume idle background push events from `ara serve`'s `GET /events` with bounded reconnect."""
        backoff = 0.5
        failures = 0
        while True:
            got_event = False
            try:
                async for event in transport.stream_background_events():
                    got_event = True
                    backoff = 0.5
                    failures = 0
                    if (
                        getattr(event, "type", None) == "CUSTOM"
                        and getattr(event, "name", None) == "ara.wakeup"
                        and isinstance(getattr(event, "value", None), dict)
                    ):
                        target_tid = event.value.get("thread_id")
                        if target_tid and target_tid != transport.thread_id:
                            continue
                        prompt = str(event.value.get("prompt") or "").strip()
                        if prompt:
                            self._on_background_wakeup(prompt)
                        continue
                    self._on_background_event(event)
                # Clean stream return without events means server doesn't support `/events` (404/405/501).
                if not got_event:
                    return
                # Clean EOF after active stream (e.g. server restart) -> reconnect once backoff elapses.
                failures += 1
            except asyncio.CancelledError:
                raise
            except PermissionError:
                log_event(
                    logger,
                    logging.WARNING,
                    "Remote /events stream unauthorized",
                    event="tui.events.unauthorized",
                    interface="tui",
                )
                return
            except Exception as exc:
                failures += 1
                log_event(
                    logger,
                    logging.DEBUG,
                    f"Remote /events stream interrupted ({type(exc).__name__})",
                    event="tui.events.error",
                    interface="tui",
                    error_type=type(exc).__name__,
                )

            if failures > 5:
                return
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, 5.0)

    def _on_background_event(self, event: Any) -> None:
        async def _deliver() -> None:
            if getattr(event, "name", None) == "ara.runtime.settings":
                if isinstance(self.transport, HttpAGUITransport):
                    self.transport.apply_runtime_settings(event.value)
                    self._permission_mode = self.transport.permission_mode
                    footer = self.query_one(StatusFooter)
                    footer.permission_mode = self._permission_mode
                    footer.reasoning_effort = self.transport.reasoning_effort
                    self._sync_composer_mode()
                return
            if getattr(event, "name", None) == "ara.plugins.reloaded":
                if isinstance(self.transport, HttpAGUITransport):
                    try:
                        await self.transport.sync_metadata()
                    except Exception:
                        pass
                self.customizations.reload()
                self.customizations.apply_to_app(self)
                self._sync_status_chips_from_transport()
                return
            actions = self.state.apply(event)
            if actions:
                await self._dismiss_welcome()
                await self._apply_actions(actions)

        if self._unmounting:
            return
        self.call_later(_deliver)

    def _on_background_wakeup(self, prompt: str) -> None:
        if self._unmounting:
            return
        self.call_later(self._submit_user_input, prompt)

    def core_commands(self) -> list[Any]:
        fn = getattr(self.transport, "list_commands", None)
        return list(fn()) if callable(fn) else []

    def _sync_status_chips_from_transport(self) -> None:
        fn = getattr(self.transport, "status_chips", None)
        if not callable(fn):
            return
        chips = tuple(fn())
        self.state.status_chips = chips
        footers = self.query(StatusFooter)
        if footers:
            footers.first().status_chips = chips

    def workspace_files(self) -> list[str]:
        if self._cached_files is None:
            self._cached_files = _iter_workspace_files(self.workspace_dir, limit=600)
        return self._cached_files

    @property
    def _is_busy(self) -> bool:
        return (
            (self._active_run_task is not None and not self._active_run_task.done())
            or self._active_interrupt_card is not None
            or (self._inline_shell_task is not None and not self._inline_shell_task.done())
        )

    def _sync_composer_mode(self) -> None:
        composers = self.query(Composer)
        if not composers:
            return
        composer = composers.first()
        if isinstance(self._active_interrupt_card, AskUserCard):
            composer.set_mode("question", permission_mode=self._permission_mode)
        elif self._active_interrupt_card is not None:
            composer.set_mode("approval", permission_mode=self._permission_mode)
        elif self.state.is_running:
            composer.set_mode("running", permission_mode=self._permission_mode)
        else:
            composer.set_mode("idle", permission_mode=self._permission_mode)

    def _on_transcript_scroll_y(self, _value: float) -> None:
        transcript = self.query_one("#transcript", VerticalScroll)
        at_bottom = transcript.scroll_y >= max(0.0, transcript.max_scroll_y - 2.0)
        bars = self.query(ActivityBar)
        if bars:
            bars.first().scrolled_up = not at_bottom and transcript.max_scroll_y > 0

    @on(Click, "#jump-latest")
    def _jump_to_latest(self) -> None:
        transcript = self.query_one("#transcript", VerticalScroll)
        transcript.scroll_end(animate=False)
        transcript.anchor()
        bars = self.query(ActivityBar)
        if bars:
            bars.first().scrolled_up = False

    def insert_file_reference(self, rel_path: str) -> None:
        self.query_one(Composer).insert_text(f"@{rel_path} ")

    # --- Live `/` Command & `@` File Autocomplete ---

    def _all_slash_suggestions(self) -> list[SuggestionItem]:
        seen: set[str] = set()
        items: list[SuggestionItem] = []
        for cmd, desc in _BUILTIN_SLASH_COMMANDS:
            key = cmd.lower()
            if key not in seen:
                seen.add(key)
                items.append(SuggestionItem(value=cmd, label=cmd, description=desc, kind="command"))
        for spec in self.core_commands():
            key = spec.name.lower()
            if key not in seen:
                seen.add(key)
                items.append(
                    SuggestionItem(
                        value=spec.name,
                        label=spec.name,
                        description=spec.description,
                        kind="command",
                    )
                )
        return items

    def _hide_suggestions(self) -> None:
        popups = self.query(SuggestionPopup)
        if popups:
            popups.first().hide()
        composers = self.query(Composer)
        if composers:
            composers.first().editor.suggestions_open = False

    @on(TextArea.Changed, "#composer-input")
    def _on_composer_changed(self, event: TextArea.Changed) -> None:
        self._refresh_suggestions(event.text_area)

    @on(TextArea.SelectionChanged, "#composer-input")
    def _on_composer_selection_changed(self, event: TextArea.SelectionChanged) -> None:
        self._refresh_suggestions(event.text_area)

    def _refresh_suggestions(self, editor: TextArea) -> None:
        if not self.is_mounted:
            return
        popups = self.query(SuggestionPopup)
        if not popups:
            return
        popup = popups.first()
        text = editor.text

        if not text:
            self._hide_suggestions()
            return

        row, col = editor.cursor_location

        # 1. `/` slash-command trigger at the start of a single-line composer
        if text.startswith("/") and "\n" not in text and " " not in text and row == 0:
            needle = text.lower()
            all_cmds = self._all_slash_suggestions()
            prefix_hits = [it for it in all_cmds if it.value.lower().startswith(needle)]
            sub_hits = [
                it
                for it in all_cmds
                if needle[1:] in it.value.lower() and it not in prefix_hits
            ]
            matches = sorted(prefix_hits + sub_hits, key=lambda it: it.value.lower() != needle)
            if matches:
                popup.show_suggestions(
                    matches, kind="command", token_start=0, token_end=len(text)
                )
                editor.suggestions_open = True  # type: ignore[attr-defined]
                editor.suggestion_text = text  # type: ignore[attr-defined]
                return
            self._hide_suggestions()
            return

        # 2. `@` workspace file trigger on the current line at the cursor
        lines = text.split("\n")
        line = lines[row] if 0 <= row < len(lines) else ""
        before = line[:col]
        at_idx = before.rfind("@")
        if at_idx != -1 and (at_idx == 0 or before[at_idx - 1].isspace()):
            query = before[at_idx + 1 :]
            if not any(ch.isspace() for ch in query):
                # Extend token end through any remaining non-whitespace suffix on this token
                end_col = col
                while end_col < len(line) and not line[end_col].isspace():
                    end_col += 1
                q_low = query.lower()
                files = self.workspace_files()
                if not q_low:
                    matched_files = files[:7]
                else:
                    matched_files = [f for f in files if q_low in f.lower()][:7]
                if matched_files:
                    file_items = [
                        SuggestionItem(
                            value=f,
                            label=f"@{f}",
                            description="file",
                            kind="file",
                        )
                        for f in matched_files
                    ]
                    line_offset = sum(len(ln) + 1 for ln in lines[:row])
                    popup.show_suggestions(
                        file_items,
                        kind="file",
                        token_start=line_offset + at_idx,
                        token_end=line_offset + end_col,
                    )
                    editor.suggestions_open = True  # type: ignore[attr-defined]
                    editor.suggestion_text = text  # type: ignore[attr-defined]
                    return

        self._hide_suggestions()

    @on(ComposerKeyNavigation)
    async def _on_composer_key_nav(self, message: ComposerKeyNavigation) -> None:
        popup = self.query_one(SuggestionPopup)
        composer = self.query_one(Composer)
        if not popup.is_open:
            composer.editor.suggestions_open = False
            return

        if message.key == "escape":
            self._hide_suggestions()
            return
        if message.key == "up":
            popup.move(-1)
            return
        if message.key == "down":
            popup.move(1)
            return

        selected = popup.selected_item
        if selected is None:
            self._hide_suggestions()
            return

        start, end = popup.token_span
        kind = popup.trigger_kind
        self._hide_suggestions()

        if kind == "command":
            if message.key == "enter":
                composer.editor.record_history(selected.value)
                composer.editor.clear()
                await self.execute_slash_command(selected.value)
                return
            # Tab completes the slash command into the editor so the user can add arguments.
            completed = f"{selected.value} "
            composer.editor.load_text(completed)
            composer.editor.move_cursor((0, len(completed)))
            return

        # `@file` completion replaces the `@prefix` token in-place and keeps focus in composer.
        current = composer.editor.text
        replacement = f"@{selected.value} "
        updated = current[:start] + replacement + current[end:]
        composer.editor.load_text(updated)
        new_pos = start + len(replacement)
        prefix_lines = updated[:new_pos].split("\n")
        composer.editor.move_cursor((len(prefix_lines) - 1, len(prefix_lines[-1])))

    async def on_prompt_submitted(self, message: PromptSubmitted) -> None:
        submitted = time.monotonic() if perf_enabled() else None
        self._hide_suggestions()
        self._close_context_menu()
        await self._submit_user_input(
            message.text,
            mode=message.mode,
            attachments=message.attachments,
            submitted=submitted,
        )

    def _close_context_menu(self) -> bool:
        menus = self.query(ComposerContextMenu)
        if menus and menus.first().is_open:
            menus.first().close_menu()
            return True
        return False

    def _open_context_menu(self, screen_x: int, screen_y: int) -> None:
        menus = self.query(ComposerContextMenu)
        if not menus:
            return
        composer = self.query_one(Composer)
        has_selection = bool(composer.editor.selected_text)
        has_attachments = bool(composer.attachments)
        menus.first().open_menu(
            x=screen_x,
            y=screen_y,
            has_selection=has_selection,
            has_attachments=has_attachments,
        )

    def on_mouse_down(self, event: MouseDown) -> None:
        menus = self.query(ComposerContextMenu)
        menu = menus.first() if menus else None
        if menu is not None and menu.is_open:
            clicked = event.widget
            if clicked is None or (clicked is not menu and menu not in clicked.ancestors):
                menu.close_menu()
                if event.button != 3:
                    return
        if event.button == 3:
            event.prevent_default()
            event.stop()
            self._open_context_menu(event.screen_x, event.screen_y)

    @on(ComposerContextMenuRequested)
    def _on_context_menu_requested(self, message: ComposerContextMenuRequested) -> None:
        self._open_context_menu(message.screen_x, message.screen_y)

    @on(ContextMenuActionSelected)
    async def _on_context_menu_action(self, message: ContextMenuActionSelected) -> None:
        composer = self.query_one(Composer)
        if message.action == "paste":
            composer.editor.focus()
            await self._paste_from_system_clipboard(allow_text_fallback=True)
        elif message.action == "copy":
            if composer.editor.selected_text:
                self.copy_to_clipboard(composer.editor.selected_text)
            composer.editor.focus()
        elif message.action == "cut":
            if composer.editor.selected_text:
                self.copy_to_clipboard(composer.editor.selected_text)
                composer.editor.replace("", *composer.editor.selection)
            composer.editor.focus()
        elif message.action == "clear_attachments":
            composer.clear_attachments()
            composer.editor.focus()

    @on(ClipboardPasteRequested)
    async def _on_clipboard_paste_requested(self, message: ClipboardPasteRequested) -> None:
        await self._paste_from_system_clipboard(allow_text_fallback=message.allow_text_fallback)

    @on(FilesPasted)
    async def _on_files_pasted(self, message: FilesPasted) -> None:
        loaded: list[ClipboardAttachment] = []
        errors: list[str] = []
        for path in message.paths:
            try:
                loaded.append(load_attachment_from_path(path))
            except Exception as exc:
                errors.append(str(exc))
        await self._stage_composer_attachments(loaded, error="; ".join(errors) if errors else None)

    async def _stage_composer_attachments(
        self,
        items: list[ClipboardAttachment],
        *,
        error: str | None = None,
    ) -> None:
        composer = self.query_one(Composer)
        if items:
            added, skipped = composer.add_attachments(items)
            if added > 0:
                names = ", ".join(att.name for att in items[:added])
                self.notify(f"Attached {names}", timeout=2.0)
            if skipped > 0:
                self.notify(
                    f"Maximum of {MAX_ATTACHMENTS_PER_MESSAGE} attachments per message reached",
                    severity="warning",
                    timeout=3.0,
                )
        if error:
            self.notify(error, severity="warning", timeout=3.5)
        composer.editor.focus()

    async def _paste_from_system_clipboard(self, *, allow_text_fallback: bool = True) -> None:
        composer = self.query_one(Composer)
        payload = await read_system_clipboard_async()
        if payload.attachments:
            await self._stage_composer_attachments(payload.attachments, error=payload.error)
            return
        if payload.text:
            from ara.tui.clipboard import parse_pasted_file_paths

            paths = parse_pasted_file_paths(payload.text)
            if paths:
                await self._on_files_pasted(FilesPasted(paths))
                return
            if allow_text_fallback:
                composer.editor.insert_pasted_text(payload.text)
                composer.editor.focus()
            return
        if allow_text_fallback and self.clipboard:
            composer.editor.insert_pasted_text(self.clipboard)
            composer.editor.focus()
            return
        if payload.error:
            self.notify(payload.error, severity="warning", timeout=4.0)
        elif allow_text_fallback:
            self.notify("Clipboard is empty", timeout=1.5)

    @staticmethod
    def _unpack_queued_entry(
        entry: tuple[str, float | None] | tuple[str, list[ClipboardAttachment], float | None],
    ) -> tuple[str, list[ClipboardAttachment], float | None]:
        if len(entry) == 2:
            text, submitted = entry
            return text, [], submitted
        return entry

    @on(WithdrawQueuedRequested)
    async def _on_withdraw_queued(self, _message: WithdrawQueuedRequested) -> None:
        if not self._queued_prompts:
            return
        recalled, recalled_attachments, _ = self._unpack_queued_entry(self._queued_prompts.pop())
        composer = self.query_one(Composer)
        composer.set_queue_count(len(self._queued_prompts))
        if recalled_attachments:
            composer.add_attachments(recalled_attachments)
        existing = composer.editor.text
        combined = f"{recalled}\n{existing}".strip() if existing.strip() else recalled
        composer.editor.load_text(combined)
        composer.editor.focus()

    @on(CycleEffortRequested)
    async def _on_cycle_effort(self, _message: CycleEffortRequested) -> None:
        if self._is_busy:
            return
        current = getattr(self.transport, "reasoning_effort", None)
        try:
            idx = _EFFORT_CYCLE.index(current)
        except ValueError:
            idx = 0
        nxt = _EFFORT_CYCLE[(idx + 1) % len(_EFFORT_CYCLE)]
        await self._set_reasoning_effort(nxt)

    @on(OpenExternalEditorRequested)
    async def _on_external_editor(self, _message: OpenExternalEditorRequested) -> None:
        import shlex
        import subprocess
        import tempfile

        composer = self.query_one(Composer)
        initial = composer.editor.expand_text()
        editor_cmd = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
        argv = shlex.split(editor_cmd)
        if not argv:
            return
        with tempfile.NamedTemporaryFile(
            mode="w+", suffix=".md", prefix="ara-prompt-", delete=False, encoding="utf-8"
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(initial)
        try:
            with self.suspend():
                subprocess.run([*argv, str(tmp_path)], check=False)
            edited = tmp_path.read_text(encoding="utf-8")
            composer.editor.clear_pasted_blocks()
            composer.editor.load_text(edited.rstrip("\n"))
            composer.editor.focus()
        except Exception as exc:
            await self._apply_actions(
                self.state.add_notice(f"External editor failed: {exc}", level="error")
            )
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    async def _cancel_inline_shell(self) -> None:
        task = self._inline_shell_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._inline_shell_task = None

    async def _start_inline_shell(self, raw_cmd: str, *, inject_context: bool) -> None:
        if self._is_busy:
            await self._apply_actions(self.state.add_notice(
                "Wait for the active operation before running a shell command.", level="warning",
            ))
            return

        async def run() -> None:
            try:
                await self._run_inline_shell(raw_cmd, inject_context=inject_context)
            finally:
                self._inline_shell_task = None
            await self._drain_queue_if_ready()

        self._inline_shell_task = asyncio.create_task(run(), name="ara-tui-inline-shell")

    async def _run_inline_shell(self, raw_cmd: str, *, inject_context: bool) -> None:
        await self._dismiss_welcome()
        cmd = raw_cmd.strip()
        if not cmd:
            return
        is_ro_agent = bool(getattr(self.transport, "is_read_only_agent", False))
        if is_ro_agent or self._permission_mode == "read-only":
            await self._apply_actions(
                self.state.add_notice(
                    "Shell escape (!cmd) is disabled in read-only mode / read-only agents.",
                    level="warning",
                )
            )
            return
        prefix = "! " if inject_context else "!! "
        await self._apply_actions(self.state.add_notice(f"Running {prefix}{cmd}…"))
        try:
            proc = await asyncio.create_subprocess_shell(
                cmd,
                cwd=str(self.workspace_dir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=os.name == "posix",
            )
            try:
                out_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=60.0)
            except (TimeoutError, asyncio.CancelledError) as exc:
                try:
                    if os.name == "posix":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except ProcessLookupError:
                    pass
                await proc.communicate()
                if isinstance(exc, asyncio.CancelledError):
                    raise
                await self._apply_actions(
                    self.state.add_notice(f"Command timed out after 60s: {cmd}", level="error")
                )
                return
            output = out_bytes.decode("utf-8", errors="replace").strip()
            rc = proc.returncode or 0
            preview = output[:3000] + ("\n… (truncated)" if len(output) > 3000 else "")
            header = f"$ {cmd} (exit {rc})"
            body = f"{header}\n{preview}" if preview else header
            await self._apply_actions(
                self.state.add_notice(body, level="error" if rc != 0 else "info")
            )
            if inject_context:
                ctx_snippet = f"[Shell output for `{cmd}` (exit {rc})]:\n```\n{output[:6000]}\n```"
                self._pending_shell_context.append(ctx_snippet)
        except Exception as exc:
            await self._apply_actions(
                self.state.add_notice(f"Shell command failed: {exc}", level="error")
            )

    async def _dismiss_welcome(self) -> None:
        if self._welcome is not None:
            await self._welcome.remove()
            self._welcome = None

    async def _submit_user_input(
        self,
        text: str,
        *,
        mode: Literal["steer", "followUp"] = "followUp",
        attachments: list[ClipboardAttachment] | None = None,
        submitted: float | None = None,
    ) -> None:
        staged = list(attachments or ())
        if not staged and text.startswith("/"):
            await self.execute_slash_command(text)
            return

        if not staged and text.startswith("!!") and len(text) > 2:
            await self._start_inline_shell(text[2:], inject_context=False)
            return

        if not staged and text.startswith("!") and len(text) > 1:
            await self._start_inline_shell(text[1:], inject_context=True)
            return

        await self._dismiss_welcome()

        if self._is_busy:
            if mode == "steer" and self._inline_shell_task is None:
                enqueue_fn = getattr(self.transport, "enqueue_prompt", None)
                if callable(enqueue_fn):
                    try:
                        wire_payload, display_text = build_tui_prompt_payload(text, staged)
                        if isinstance(wire_payload, list):
                            await enqueue_fn(display_text, kind="steer", content=wire_payload)
                        else:
                            await enqueue_fn(wire_payload, kind="steer")
                        preview = display_text[:120] or (
                            f"[{len(staged)} attachment{'s' if len(staged) != 1 else ''}]"
                        )
                        await self._apply_actions(
                            self.state.add_notice(f"⚡ Steering mid-run: {preview}")
                        )
                        return
                    except Exception:
                        pass
            self._queued_prompts.append((text, staged, submitted))
            self.query_one(Composer).set_queue_count(len(self._queued_prompts))
            return

        await self._start_run(prompt=self._add_shell_context(text), attachments=staged, submitted=submitted)

    def _add_shell_context(self, prompt: str) -> str:
        if not self._pending_shell_context:
            return prompt
        context = "\n\n".join(self._pending_shell_context)
        self._pending_shell_context.clear()
        return f"{context}\n\n{prompt}".strip()

    async def _start_run(
        self,
        *,
        prompt: UserMessageContent | None = None,
        attachments: list[ClipboardAttachment] | None = None,
        resume: list[InterruptDecision] | None = None,
        forwarded_props: dict[str, Any] | None = None,
        display_label: str | None = None,
        submitted: float | None = None,
        queued: bool = False,
    ) -> None:
        turn_perf = None
        if perf_enabled():
            dequeued_at = time.monotonic()
            submit_time = dequeued_at if submitted is None else submitted
            turn_perf = _TurnRenderPerf(
                submitted=submit_time, queue_wait_ms=(dequeued_at - submit_time) * 1000 if queued else 0.0,
            )

        wire_prompt: UserMessageContent | None = prompt
        display_text: str | None = None
        display_attachments: list[UserAttachmentSummary] = []

        if attachments:
            raw_text = prompt if isinstance(prompt, str) else extract_text_from_content(prompt)
            wire_prompt, display_text = build_tui_prompt_payload(raw_text, attachments)
            display_attachments = [
                UserAttachmentSummary(
                    kind=att.kind,
                    name=att.name,
                    mime_type=att.mime_type,
                    size_bytes=att.size_bytes,
                )
                for att in attachments
                if att.kind != "text"
            ]
        elif isinstance(prompt, str):
            display_text = display_label if display_label is not None else prompt
        elif display_label is not None:
            display_text = display_label
        elif isinstance(prompt, list):
            display_text = extract_text_from_content(prompt)
            for part in prompt:
                ptype = getattr(part, "type", None)
                if ptype == "text":
                    continue
                meta = getattr(part, "metadata", None)
                meta_dict = meta if isinstance(meta, dict) else {}
                src = getattr(part, "source", None)
                mime = str(getattr(src, "mime_type", None) or "application/octet-stream")
                kind = ptype if ptype in ("image", "audio", "video", "document") else "document"
                fname = str(meta_dict.get("filename") or f"{kind} ({mime})")
                size_val = meta_dict.get("sizeBytes")
                display_attachments.append(
                    UserAttachmentSummary(
                        kind=kind,  # type: ignore[arg-type]
                        name=fname,
                        mime_type=mime,
                        size_bytes=int(size_val) if isinstance(size_val, int) else None,
                    )
                )

        if display_text is not None or display_attachments:
            await self._apply_actions(
                self.state.add_user_prompt(display_text or "", attachments=display_attachments)
            )
        span_input_text = (
            extract_text_from_content(wire_prompt, include_attachment_fallback=True)
            if wire_prompt is not None
            else None
        )

        async def _consume() -> None:
            thread_token = set_thread_id_context(self.transport.thread_id)
            started_at = time.monotonic()
            output_chunks: list[str] = []
            self._turn_render_perf = turn_perf
            try:
                with start_active_span(
                    "ara.tui.turn",
                    tracer_name="ara.tui.app",
                    kind="client",
                    openinference_kind="CHAIN",
                    attributes={
                        "ara.interface": "tui",
                        "ara.thread_id": self.transport.thread_id,
                        "session.id": self.transport.thread_id,
                        "gen_ai.conversation.id": self.transport.thread_id,
                        "ara.model": self.transport.model_label,
                        "ara.permission_mode": self._permission_mode,
                        "ara.resume": bool(resume),
                    },
                ) as span:
                    record_span_input(span, span_input_text)
                    trace_id = current_trace_id()
                    if trace_id:
                        self._last_trace_id = trace_id
                    log_event(
                        logger,
                        logging.INFO,
                        "TUI turn started",
                        event="tui.turn.start",
                        interface="tui",
                        model=self.transport.model_label,
                        permission_mode=self._permission_mode,
                    )
                    tui_outcome = "ok"
                    try:
                        if forwarded_props:
                            stream_iter = self.transport.stream_run(
                                wire_prompt, resume=resume, forwarded_props=forwarded_props
                            )
                        else:
                            stream_iter = self.transport.stream_run(wire_prompt, resume=resume)
                        async for event in stream_iter:
                            if turn_perf is not None:
                                turn_perf.record_event(event)
                            ev_type = getattr(event, "type", None)
                            if ev_type in ("TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CHUNK"):
                                delta = getattr(event, "delta", None)
                                if isinstance(delta, str) and delta:
                                    output_chunks.append(delta)
                            if ev_type == "RUN_ERROR":
                                tui_outcome = "error"
                                record_span_error(
                                    span,
                                    str(getattr(event, "message", "Run error")),
                                    error_type="RunError",
                                )
                            elif ev_type == "RUN_FINISHED":
                                outcome_type = getattr(getattr(event, "outcome", None), "type", None)
                                if outcome_type == "cancelled":
                                    tui_outcome = "cancelled"
                                    record_span_cancelled(span)
                                elif outcome_type == "interrupt":
                                    tui_outcome = "interrupted"
                            action_start = time.monotonic() if turn_perf is not None else 0
                            actions = self.state.apply(event)
                            await self._apply_actions(actions)
                            if turn_perf is not None and actions:
                                turn_perf.action_batch_max_ms = max(
                                    turn_perf.action_batch_max_ms, (time.monotonic() - action_start) * 1000,
                                )
                                self._probe_turn_refresh(turn_perf)
                    except asyncio.CancelledError:
                        tui_outcome = "cancelled"
                        record_span_cancelled(span)
                        duration_ms = int((time.monotonic() - started_at) * 1000)
                        log_event(
                            logger,
                            logging.INFO,
                            "TUI turn cancelled",
                            event="tui.turn.cancelled",
                            interface="tui",
                            model=self.transport.model_label,
                            duration_ms=duration_ms,
                            outcome="cancelled",
                        )
                    except Exception as exc:
                        tui_outcome = "error"
                        record_span_error(span, str(exc), error_type=type(exc).__name__)
                        duration_ms = int((time.monotonic() - started_at) * 1000)
                        log_event(
                            logger,
                            logging.ERROR,
                            f"TUI stream error ({type(exc).__name__})",
                            event="tui.turn.error",
                            interface="tui",
                            model=self.transport.model_label,
                            duration_ms=duration_ms,
                            error_type=type(exc).__name__,
                            outcome="error",
                        )
                        await self._apply_actions(
                            self.state.add_notice(f"Stream error: {exc}", level="error")
                        )
                        self.state.is_running = False
                        self._set_running_chrome(False)
                    else:
                        if output_chunks:
                            record_span_output(span, "".join(output_chunks))
                        if turn_perf is not None and turn_perf.cancel_requested and tui_outcome == "ok":
                            tui_outcome = "cancelled"
                            record_span_cancelled(span)
                        if tui_outcome in ("ok", "interrupted"):
                            record_span_ok(span)
                        if turn_perf is None:
                            self._log_turn_finish(started_at, tui_outcome)
                    finally:
                        if turn_perf is not None:
                            turn_duration_ms = int((time.monotonic() - started_at) * 1000)
                            try:
                                await self._finalize_streaming_markdown()
                                if not self._unmounting and tui_outcome in ("ok", "interrupted"):
                                    await self._wait_for_turn_refresh(turn_perf)
                            finally:
                                fields = turn_perf.fields()
                                if span is not None:
                                    span.set_attributes({f"ara.tui.{key}": value for key, value in fields.items()})
                                    if turn_perf.run_id:
                                        span.set_attribute("ara.run_id", turn_perf.run_id)
                                self._log_turn_finish(
                                    started_at, tui_outcome, duration_ms=turn_duration_ms,
                                    run_id=turn_perf.run_id, perf_schema_version=1, **fields,
                                )
                                self._turn_render_perf = None
            finally:
                # Close the turn span & reset thread context BEFORE draining the queue
                # so the next queued turn starts a fresh root trace instead of nesting.
                reset_thread_id_context(thread_token)
                self._active_run_task = None
                if turn_perf is None:
                    await self._finalize_streaming_markdown()
                if not self.state.pending_interrupts and self.state.pending_ask_user is None:
                    await self._remove_active_card()
                self._sync_composer_mode()
                await self._drain_queue_if_ready()

        self._active_run_task = asyncio.create_task(_consume(), name="ara-tui-consumer")

    def _log_turn_finish(
        self,
        started_at: float,
        outcome: str,
        *,
        duration_ms: int | None = None,
        **fields: str | int | float | None,
    ) -> None:
        elapsed_ms = (
            duration_ms if duration_ms is not None else int((time.monotonic() - started_at) * 1000)
        )
        elapsed_label = f"{elapsed_ms / 1000:.1f}s" if elapsed_ms >= 1000 else f"{elapsed_ms}ms"
        model = self.transport.model_label
        log_event(
            logger, logging.INFO,
            f"TUI turn finished ({outcome}, {model}, {elapsed_label})",
            event="tui.turn.finish", interface="tui", model=model,
            duration_ms=elapsed_ms, outcome=outcome, **fields,
        )

    def _probe_turn_refresh(self, perf: _TurnRenderPerf) -> None:
        if self._turn_render_perf is not perf or self._unmounting or perf.refresh_since is not None:
            return
        perf.refresh_since = time.monotonic()
        perf.refresh_done.clear()
        if not self.call_after_refresh(self._record_turn_refresh, perf):
            perf.refresh_since = None

    def _record_turn_refresh(self, perf: _TurnRenderPerf) -> None:
        if self._turn_render_perf is not perf or perf.refresh_since is None:
            return
        now = time.monotonic()
        wait_ms = (now - perf.refresh_since) * 1000
        perf.refresh_since = None
        perf.refresh_wait_max_ms = max(perf.refresh_wait_max_ms, wait_ms)
        perf.refresh_stall_count += wait_ms > 50
        if (widget := perf.first_text_widget) is not None:
            perf.first_text_widget = None
            perf.first_text_checked = True
            if widget.is_mounted and widget.is_on_screen and widget.screen is self.screen:
                perf.first_visible_text_ms = (now - perf.submitted) * 1000
        perf.refresh_done.set()

    async def _wait_for_turn_refresh(self, perf: _TurnRenderPerf) -> None:
        # A short one-token stream can finish before Textual paints its last update.
        try:
            async with asyncio.timeout(0.25):
                while perf.pending_markdown or perf.refresh_since is not None:
                    await perf.refresh_done.wait()
                    perf.refresh_done.clear()
        except TimeoutError:
            pass

    def _markdown_update_start(self, perf: _TurnRenderPerf) -> None:
        perf.pending_markdown += 1

    def _markdown_update_complete(
        self, perf: _TurnRenderPerf, widget: Markdown, elapsed_ms: float, nonempty: bool, completed: bool,
    ) -> None:
        perf.pending_markdown -= 1
        if self._turn_render_perf is not perf:
            return
        if completed:
            perf.markdown_update_count += 1
            perf.markdown_update_total_ms += elapsed_ms
            perf.markdown_update_max_ms = max(perf.markdown_update_max_ms, elapsed_ms)
            if nonempty and not perf.first_text_checked and perf.first_text_widget is None:
                perf.first_text_widget = widget
            self._probe_turn_refresh(perf)
        if perf.refresh_since is None:
            perf.refresh_done.set()

    def _set_running_chrome(self, running: bool) -> None:
        bars = self.query(ActivityBar)
        if bars:
            bars.first().running = running
        footers = self.query(StatusFooter)
        if footers:
            footers.first().running = running
        self._sync_composer_mode()

    async def _finalize_streaming_markdown(self) -> None:
        for widget in self._widgets_by_id.values():
            if isinstance(widget, AssistantMarkdownBlock):
                await widget.finish()

    async def _drain_queue_if_ready(self) -> None:
        if self._unmounting or self._is_busy or self.state.pending_interrupts:
            return
        if self._queued_prompts:
            next_prompt, next_attachments, submitted = self._unpack_queued_entry(
                self._queued_prompts.popleft()
            )
            self.query_one(Composer).set_queue_count(len(self._queued_prompts))
            await self._start_run(
                prompt=self._add_shell_context(next_prompt),
                attachments=next_attachments,
                submitted=submitted,
                queued=True,
            )
            return
        pop_fn = getattr(self.transport, "pop_next_queued", None)
        if callable(pop_fn):
            leftover = pop_fn()
            if (isinstance(leftover, str) and leftover.strip()) or (
                isinstance(leftover, list) and leftover
            ):
                await self._start_run(prompt=leftover)

    async def _apply_actions(self, actions: list[UIAction]) -> None:
        if not self.is_mounted:
            return
        transcripts = self.query("#transcript")
        footers = self.query(StatusFooter)
        if not transcripts or not footers:
            return
        transcript = cast(VerticalScroll, transcripts.first())
        footer = footers.first()

        for action in actions:
            match action:
                case AppendItemAction(item=item, before_item_id=before_item_id):
                    widget = self._make_widget(item)
                    self._widgets_by_id[item.id] = widget
                    before = self._widgets_by_id.get(before_item_id) if before_item_id else None
                    await transcript.mount(widget, before=before)

                case UpdateItemAction(
                    item_id=item_id,
                    item=item,
                    delta=delta,
                    done=done,
                    render_body=render_body,
                ):
                    widget = self._widgets_by_id.get(item_id)
                    if isinstance(widget, AssistantMarkdownBlock):
                        if delta:
                            await widget.push_delta(delta)
                        if done:
                            await widget.finish()
                    elif isinstance(widget, ToolCallBlock) and isinstance(item, ToolCallItem):
                        widget.refresh_from_item(item, render_body=render_body)
                    elif isinstance(widget, ReasoningBlock) and isinstance(item, ReasoningItem):
                        widget.refresh_from_item(item)
                    elif isinstance(widget, McpAppBlock) and isinstance(item, McpAppItem):
                        widget.refresh_from_item(item)
                    elif isinstance(widget, A2UISurfaceBlock) and isinstance(item, A2UISurfaceItem):
                        await widget.refresh_from_item(
                            item,
                            custom_renderers=self.customizations.a2ui_components,
                        )

                case RemoveItemAction(item_id=item_id):
                    widget = self._widgets_by_id.pop(item_id, None)
                    if widget is not None:
                        await widget.remove()

                case RunStateChangedAction(running=running):
                    self._set_running_chrome(running)

                case UsageUpdatedAction(usage=usage):
                    footer.usage = usage

                case StatusChipsUpdatedAction(chips=chips):
                    self._base_status_chips = chips
                    self._sync_footer_chips(footer)

                case CanvasUpdatedAction(
                    tile_count=tile_count,
                    reveal_hint=reveal_hint,
                    needs_resync=needs_resync,
                ):
                    if needs_resync:
                        get_surfaces_fn = getattr(self.transport, "get_surfaces", None)
                        if callable(get_surfaces_fn):
                            try:
                                proj = await get_surfaces_fn()
                                if (
                                    isinstance(proj, dict)
                                    and isinstance(proj.get("canvasRev"), int)
                                    and proj["canvasRev"] >= self.state.canvas_rev
                                ):
                                    await self._apply_actions(self.state.hydrate_surfaces(proj))
                                    continue
                            except Exception:
                                pass
                    self._sync_footer_chips(footer)
                    if tile_count == 0 and self._canvas_open:
                        self._set_canvas_open(False)
                    elif reveal_hint == "user" and tile_count > 0:
                        self._set_canvas_open(True)
                    if self._canvas_open or self._canvas_tile_widgets:
                        await self._refresh_canvas_pane()

                case InterruptRequestedAction(interrupts=interrupts):
                    await self._mount_interrupt_card(ApprovalCard(interrupts))

                case AskUserResolvedAction():
                    await self._remove_active_card()
                    self.query_one(Composer).editor.focus()

                case AskUserRequestedAction(prompt=prompt):
                    if prompt.approval_tool:
                        detail = prompt.questions[0].question.strip() if prompt.questions else ""
                        intr = InterruptPrompt(
                            id=prompt.request_id,
                            reason=prompt.approval_tool,
                            message=detail or "Approval details unavailable.",
                        )
                        await self._mount_interrupt_card(ApprovalCard([intr], inline=True, can_approve=bool(detail)))
                    else:
                        await self._mount_interrupt_card(AskUserCard(prompt))

                case ClearTranscriptAction(keep_active_card=keep_active_card):
                    for child in list(transcript.children):
                        if keep_active_card and child is self._active_interrupt_card:
                            continue
                        await child.remove()
                    self._widgets_by_id.clear()
                    self._welcome = None
                    if not keep_active_card:
                        self._active_interrupt_card = None

    def _make_widget(self, item: TranscriptItem) -> Widget:
        match item:
            case UserPromptItem():
                return UserPromptBlock(item)
            case AssistantMessageItem():
                if (perf := self._turn_render_perf) is not None:
                    return AssistantMarkdownBlock(
                        item, on_update_start=partial(self._markdown_update_start, perf),
                        on_update_complete=partial(self._markdown_update_complete, perf),
                    )
                return AssistantMarkdownBlock(item)
            case ReasoningItem():
                return ReasoningBlock(item, expanded=self._thinking_expanded)
            case ToolCallItem():
                return ToolCallBlock(item, expanded=self._tools_expanded)
            case McpAppItem():
                return McpAppBlock(item, expanded=False)
            case A2UISurfaceItem():
                return A2UISurfaceBlock(
                    item,
                    custom_renderers=self.customizations.a2ui_components,
                )
            case NoticeItem():
                return NoticeBlock(item)

    async def _mount_interrupt_card(self, card: Widget) -> None:
        transcript = self.query_one("#transcript", VerticalScroll)
        await self._remove_active_card()
        self._active_interrupt_card = card
        await transcript.mount(card)
        self._sync_composer_mode()
        transcript.scroll_end(animate=False)

    async def _remove_active_card(self) -> None:
        if self._active_interrupt_card is not None:
            card = self._active_interrupt_card
            self._active_interrupt_card = None
            await card.remove()
            self._sync_composer_mode()

    async def _cancel_active_run(self) -> None:
        if pending := self.state.pending_ask_user:
            self.transport.answer_ask_user(pending.request_id, {}, {}, cancelled=True)
        self.state.clear_pending_ask_user()
        self.state.clear_pending_interrupts()
        await self._remove_active_card()

        task = self._active_run_task
        if task is not None and not task.done():
            if self._turn_render_perf is not None:
                self._turn_render_perf.cancel_requested = True
            self.transport.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=2.0)
            except (TimeoutError, asyncio.CancelledError):
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                if isinstance(self.transport, HttpAGUITransport):
                    await self._apply_actions(self.state.add_notice(
                        "The server did not confirm cancellation.", level="warning",
                    ))
        await self._apply_actions(self.state.settle_tools("Cancelled by the user"))
        self.state.is_running = False
        self._set_running_chrome(False)

    async def on_approval_submitted(self, message: ApprovalSubmitted) -> None:
        await self._remove_active_card()
        self.state.clear_pending_interrupts()
        if message.receipt:
            await self._apply_actions(self.state.add_notice(message.receipt))
        self.query_one(Composer).editor.focus()
        await self._start_run(prompt=None, resume=message.decisions)

    async def on_ask_user_submitted(self, message: AskUserSubmitted) -> None:
        pending = self.state.pending_ask_user
        if pending is None or pending.request_id != message.request_id:
            return
        if isinstance(self.transport, HttpAGUITransport):
            try:
                ok, status, detail = await self.transport.submit_ask_user_answer(
                    message.request_id,
                    message.answers,
                    message.custom_answers,
                    cancelled=message.cancelled,
                )
            except Exception as exc:
                if isinstance(self._active_interrupt_card, AskUserCard):
                    self._active_interrupt_card.allow_retry()
                await self._apply_actions(
                    self.state.add_notice(
                        f"Failed to send answer ({type(exc).__name__}); retry or press Esc to cancel.",
                        level="error",
                    )
                )
                return
            if not ok:
                if status == 404:
                    if self.state.pending_ask_user is not pending:
                        return
                    self.state.clear_pending_ask_user()
                    await self._remove_active_card()
                    await self._apply_actions(
                        self.state.add_notice("Question expired on server.", level="warning")
                    )
                    self.query_one(Composer).editor.focus()
                    return
                if isinstance(self._active_interrupt_card, AskUserCard):
                    self._active_interrupt_card.allow_retry()
                await self._apply_actions(
                    self.state.add_notice(
                        f"Server rejected answer (HTTP {status}: {detail or 'error'}); retry or press Esc to cancel.",
                        level="error",
                    )
                )
                return
        else:
            self.transport.answer_ask_user(
                message.request_id,
                message.answers,
                message.custom_answers,
                cancelled=message.cancelled,
            )

        if self.state.pending_ask_user is pending:
            self.state.clear_pending_ask_user()
            await self._remove_active_card()
        if message.receipt:
            await self._apply_actions(self.state.add_notice(message.receipt))
        if self._active_interrupt_card is None:
            self.query_one(Composer).editor.focus()
        await self._drain_queue_if_ready()

    def _spawn_extension_stream(self, stream_factory: Callable[[], Any], *, label: str) -> None:
        """Consume a command or A2UI action AG-UI stream in a background task.

        Never awaited directly inside Textual `@on(...)` handlers so `AskUserSubmitted`
        messages can be pumped concurrently without deadlocking.
        """
        async def _runner() -> None:
            try:
                await self._dismiss_welcome()
                async for ev in stream_factory():
                    actions = self.state.apply(ev)
                    await self._apply_actions(actions)
                    if label in ("Command /plugins", "Command /mcp"):
                        for action in actions:
                            item = getattr(action, "item", None)
                            if isinstance(item, A2UISurfaceItem):
                                widget = self._widgets_by_id.get(item.id)
                                if widget is not None:
                                    self.query_one("#transcript", VerticalScroll).scroll_to_widget(widget, animate=False)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self._apply_actions(
                    self.state.add_notice(f"{label} failed: {exc}", level="error")
                )

        def _start() -> None:
            if self._unmounting:
                return
            task = asyncio.create_task(_runner(), name=f"ara-tui-ext-{label}")
            self._ext_stream_tasks.add(task)
            task.add_done_callback(self._ext_stream_tasks.discard)

        self.call_later(_start)

    def _sync_footer_chips(self, footer: StatusFooter | None = None) -> None:
        target = footer
        if target is None:
            footers = self.query(StatusFooter)
            if not footers:
                return
            target = footers.first()
        chips = list(self._base_status_chips)
        tile_count = self.state.canvas_tile_count()
        if tile_count > 0:
            chips.append(
                StatusChip(
                    id="ara-canvas",
                    label=f"canvas:{tile_count}" + (" [open]" if self._canvas_open else " (Ctrl+G)"),
                    tone="accent",
                )
            )
        target.status_chips = tuple(chips)

    def _set_canvas_open(self, open_flag: bool) -> None:
        self._canvas_open = open_flag
        transcript = self.query_one("#transcript", VerticalScroll)
        canvas_pane = self.query_one("#canvas-pane", VerticalScroll)
        if open_flag:
            transcript.add_class("hidden")
            canvas_pane.remove_class("hidden")
        else:
            canvas_pane.add_class("hidden")
            transcript.remove_class("hidden")
        self._sync_footer_chips()

    async def _refresh_canvas_pane(self) -> None:
        async with self._canvas_refresh_lock:
            canvas_pane = self.query_one("#canvas-pane", VerticalScroll)
            header = canvas_pane.query_one(".canvas-header", Static)
            pages = self.state.canvas_pages
            active_pid = self.state.resolved_active_page_id()
            tiles = self.state.active_page_canvas_tiles()
            noun = "tile" if len(tiles) == 1 else "tiles"
            if len(pages) > 1:
                tabs = " · ".join(
                    f"[{p['title']} ({len(p.get('order') or [])})]"
                    if p["id"] == active_pid
                    else f"{p['title']} ({len(p.get('order') or [])})"
                    for p in pages
                )
                header.update(f"Canvas: {tabs} — /canvas page <id> · Ctrl+G to close")
            else:
                header.update(f"Canvas ({len(tiles)} {noun}) — Esc or Ctrl+G to return to chat")
            live = {tile.id for tile in tiles}
            for iid in self._canvas_tile_widgets.keys() - live:
                await self._canvas_tile_widgets.pop(iid).remove()
                self._canvas_tile_items.pop(iid, None)
            for tile in tiles:
                widget = self._canvas_tile_widgets.get(tile.id)
                if widget is None:
                    widget = A2UISurfaceBlock(tile, custom_renderers=self.customizations.a2ui_components)
                    await canvas_pane.mount(widget)
                    self._canvas_tile_widgets[tile.id] = widget
                elif self._canvas_tile_items[tile.id] != tile:
                    await widget.refresh_from_item(tile, custom_renderers=self.customizations.a2ui_components)
                self._canvas_tile_items[tile.id] = tile
            previous = header
            for tile in tiles:
                widget = self._canvas_tile_widgets[tile.id]
                if canvas_pane.children[canvas_pane.children.index(previous) + 1] is not widget:
                    canvas_pane.move_child(widget, after=previous)
                previous = widget

    async def action_toggle_canvas(self) -> None:
        next_open = not self._canvas_open
        self._set_canvas_open(next_open)
        if next_open:
            await self._refresh_canvas_pane()

    @on(A2UIPinRequested)
    async def _handle_a2ui_pin(self, message: A2UIPinRequested) -> None:
        promote_fn = getattr(self.transport, "promote_surface", None)
        if not callable(promote_fn):
            return
        try:
            commit = await promote_fn(message.instance_id)
            if isinstance(commit, dict):
                await self._apply_actions(
                    self.state.apply(CustomEvent(name="ara.canvas.commit", value=commit))
                )
        except Exception as exc:
            await self._apply_actions(self.state.add_notice(f"Pin failed: {exc}", level="error"))

    @on(A2UICanvasControlRequested)
    async def _handle_a2ui_canvas_control(self, message: A2UICanvasControlRequested) -> None:
        if message.op == "jump":
            self._set_canvas_open(True)
            await self._refresh_canvas_pane()
            return
        if message.op in ("move_up", "move_down"):
            arrange_fn = getattr(self.transport, "arrange_canvas", None)
            if not callable(arrange_fn):
                return
            ids = [t.instance_id for t in self.state.canvas_tiles() if t.instance_id]
            if message.instance_id not in ids:
                return
            idx = ids.index(message.instance_id)
            nxt = idx - 1 if message.op == "move_up" else idx + 1
            if 0 <= nxt < len(ids):
                ids[idx], ids[nxt] = ids[nxt], ids[idx]
                commit = await arrange_fn(ids)
                if isinstance(commit, dict):
                    await self._apply_actions(
                        self.state.apply(CustomEvent(name="ara.canvas.commit", value=commit))
                    )
            return
        if message.op == "dismiss":
            dismiss_fn = getattr(self.transport, "dismiss_surface", None)
            if not callable(dismiss_fn):
                return
            commit = await dismiss_fn(message.instance_id)
            if isinstance(commit, dict):
                await self._apply_actions(
                    self.state.apply(CustomEvent(name="ara.canvas.commit", value=commit))
                )

    async def _submit_a2ui_action(self, action_envelope: dict[str, Any], *, summary: str) -> None:
        """Submit a model-authored A2UI v1.0 action directly to the agent, NEVER through slash/`!` command parsing."""
        import inspect

        if self._is_busy:
            await self._apply_actions(self.state.add_notice(
                "Wait for the current turn before triggering this action.", level="warning",
            ))
            return
        self.query_one(Composer).editor.focus()
        await self._dismiss_welcome()
        stream_sig = inspect.signature(self.transport.stream_run)
        if "forwarded_props" in stream_sig.parameters:
            await self._start_run(
                prompt=None,
                forwarded_props={"a2uiAction": action_envelope},
                display_label=summary,
            )
            return

        # Fallback for custom/test transports that do not accept `forwarded_props`:
        # still bypasses `_submit_user_input`, `execute_slash_command`, and `_run_inline_shell`!
        wire_text = f"{summary}\n\n```json\n{json.dumps(action_envelope, ensure_ascii=False)}\n```"
        await self._start_run(prompt=wire_text, display_label=summary)

    @on(A2UIActionTriggered)
    async def _handle_a2ui_action(self, message: A2UIActionTriggered) -> None:
        # Plugin-owned namespaced surfaces (`<plugin>:<local>`) dispatch directly (0 LLM tokens).
        dispatch_fn = getattr(self.transport, "dispatch_action", None)
        if ":" in message.surface_id and callable(dispatch_fn):
            self._spawn_extension_stream(
                lambda: dispatch_fn(
                    message.surface_id,
                    message.name,
                    source_component_id=message.source_component_id,
                    timestamp=message.timestamp,
                    context=message.context,
                    user_message=message.user_message,
                ),
                label=f"Action {message.name}",
            )
            return

        # Model-authored managed Canvas/inline surfaces use unified surface-action endpoint
        # (supports both idle turn and mid-run steer without routing through `/` or `!` parsing).
        trigger_fn = getattr(self.transport, "trigger_surface_action", None)
        if message.instance_id and callable(trigger_fn):
            if self._active_interrupt_card is not None or (
                self._inline_shell_task is not None and not self._inline_shell_task.done()
            ):
                await self._apply_actions(self.state.add_notice("Finish the pending interaction before clicking this button.", level="warning"))
                return
            try:
                res = await trigger_fn(
                    message.instance_id,
                    message.surface_id,
                    message.name,
                    label=message.user_message or message.name,
                    payload=message.context,
                    data_model=message.data_model,
                    source_component_id=message.source_component_id,
                    timestamp=message.timestamp,
                    user_message=message.user_message,
                )
            except Exception as exc:
                await self._apply_actions(
                    self.state.add_notice(f"Surface action failed: {exc}", level="error")
                )
                return
            if isinstance(res, dict):
                if isinstance(res.get("message"), str) and res["message"].strip():
                    await self._apply_actions(self.state.add_notice(res["message"], level="info"))
                if res.get("mode") in ("turn", "code+prompt") and isinstance(res.get("prompt"), str):
                    if self._is_busy:
                        await self._apply_actions(self.state.add_notice("Another operation is already running.", level="warning"))
                        return
                    await self._dismiss_welcome()
                    if not self._is_busy:
                        await self._start_run(prompt=res["prompt"])
            return

        action_envelope: dict[str, Any] = {
            "version": "1.0",
            "action": {
                "name": message.name,
                "surfaceId": message.surface_id,
                "sourceComponentId": message.source_component_id,
                "timestamp": message.timestamp,
                "context": message.context,
                **({"userMessage": message.user_message} if message.user_message else {}),
            },
        }
        summary = message.user_message or f"A2UI action `{message.name}` on `{message.surface_id}`"
        await self._submit_a2ui_action(action_envelope, summary=summary)

    # --- Actions & Slash Commands ---

    def action_toggle_tools(self) -> None:
        self._tools_expanded = not self._tools_expanded
        for widget in self._widgets_by_id.values():
            if isinstance(widget, ToolCallBlock):
                widget.set_expanded(self._tools_expanded)

    def action_toggle_thinking(self) -> None:
        self._thinking_expanded = not self._thinking_expanded
        for widget in self._widgets_by_id.values():
            if isinstance(widget, ReasoningBlock):
                widget.set_expanded(self._thinking_expanded)

    async def action_clear_view(self) -> None:
        await self._apply_actions(self.state.clear(keep_pending=True, keep_active_text=True))

    async def action_cancel_run(self) -> None:
        if self._close_context_menu():
            self.query_one(Composer).editor.focus()
            return

        if self._canvas_open:
            self._set_canvas_open(False)
            self.query_one(Composer).editor.focus()
            return

        picker = self.query_one(InlinePickerPanel)
        if picker.is_open:
            picker.close_picker()
            self.query_one(Composer).editor.focus()
            return

        popup = self.query_one(SuggestionPopup)
        if popup.is_open:
            self._hide_suggestions()
            return

        if isinstance(self._active_interrupt_card, ApprovalCard) and self.state.pending_interrupts:
            decisions = [
                InterruptDecision(interrupt_id=intr.id, approved=False, cancelled=True)
                for intr in self.state.pending_interrupts
            ]
            await self._remove_active_card()
            self.state.clear_pending_interrupts()
            await self._apply_actions(self.state.add_notice("approval cancelled", level="warning"))
            self.query_one(Composer).editor.focus()
            await self._start_run(prompt=None, resume=decisions)
            return

        if self._inline_shell_task is not None:
            await self._cancel_inline_shell()
            await self._apply_actions(self.state.add_notice("Shell command cancelled", level="warning"))
            await self._drain_queue_if_ready()
            return

        if self._is_busy:
            await self._cancel_active_run()
            self.query_one(Composer).editor.focus()
            await self._drain_queue_if_ready()

    async def action_smart_interrupt(self) -> None:
        focused = self.focused
        if isinstance(focused, TextArea) and focused.selected_text:
            self.copy_to_clipboard(focused.selected_text)
            return
        if isinstance(focused, Input) and focused.selected_text:
            self.copy_to_clipboard(focused.selected_text)
            return

        if self._is_busy:
            await self.action_cancel_run()
            return

        composer = self.query_one(Composer)
        if composer.editor.text or composer.attachments:
            composer.editor.clear()
            composer.clear_attachments()
            return
        now = time.monotonic()
        if now - self._last_ctrl_c_at < 1.5:
            self.exit()
            return
        self._last_ctrl_c_at = now
        self.notify("Press Ctrl+C again to quit", timeout=1.5)

    async def execute_slash_command(self, raw: str) -> None:
        try:
            await self._execute_slash_command(raw)
        except (HTTPError, OSError) as exc:
            await self._apply_actions(self.state.add_notice(str(exc), level="error"))

    async def _execute_slash_command(self, raw: str) -> None:
        parts = raw.strip().split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/quit", "/exit", "/q"):
            self.exit()
            return

        if cmd == "/help":
            await self._dismiss_welcome()
            help_text = _SLASH_HELP
            builtin_cmds = {name.split()[0] for name, _ in _BUILTIN_SLASH_COMMANDS}
            extra_cmds = [
                spec for spec in self.core_commands() if spec.name not in builtin_cmds
            ]
            if extra_cmds:
                lines = ["", "Extensions & Core Commands:"]
                for spec in extra_cmds:
                    lines.append(f"  {spec.name:<28} {spec.description}")
                help_text = help_text + "\n" + "\n".join(lines)
            await self._apply_actions(self.state.add_notice(help_text))
            return

        if cmd == "/clear":
            await self._cancel_inline_shell()
            self._queued_prompts.clear()
            self.query_one(Composer).set_queue_count(0)
            await self._cancel_active_run()
            self.transport.reset()
            self.state.active_thread_id = self.transport.thread_id
            self._reset_usage()
            await self._apply_actions(self.state.clear(keep_pending=False, reset_canvas=True))
            await self._restart_remote_background_events()
            await self._apply_actions(self.state.add_notice("Conversation cleared"))
            return

        if cmd == "/tools":
            self.action_toggle_tools()
            label = "expanded" if self._tools_expanded else "collapsed"
            await self._apply_actions(self.state.add_notice(f"Tool output: {label}"))
            return

        if cmd == "/thinking":
            self.action_toggle_thinking()
            label = "expanded" if self._thinking_expanded else "collapsed"
            await self._apply_actions(self.state.add_notice(f"Thinking blocks: {label}"))
            return

        if cmd == "/canvas" and not arg:
            await self.action_toggle_canvas()
            return

        if cmd == "/canvas" and arg:
            arg_parts = arg.strip().split()
            if (
                len(arg_parts) == 2
                and arg_parts[0].lower() == "page"
                and arg_parts[1].lower() not in ("new", "add", "create", "rename", "rm", "remove", "delete")
            ):
                if self.state.select_canvas_page(arg_parts[1]):
                    self._set_canvas_open(True)
                    await self._refresh_canvas_pane()
                    return

        if cmd == "/theme":
            await self._dismiss_welcome()
            if not arg:
                names = ", ".join(sorted(self.available_themes))
                await self._apply_actions(
                    self.state.add_notice(f"Active theme: {self.theme}\n  Available: {names}")
                )
                return
            resolved = self._resolve_theme_name(arg)
            if resolved is None:
                await self._apply_actions(
                    self.state.add_notice(f"Unknown theme: {arg}", level="error")
                )
                return
            self.theme = resolved
            await self._apply_actions(self.state.add_notice(f"Switched theme to {resolved}"))
            return

        if cmd == "/reload":
            await self._dismiss_welcome()
            self._cached_files = None
            self._cached_models = None
            parts_msg: list[str] = []
            reload_fn = getattr(self.transport, "reload_plugins", None)
            if callable(reload_fn):
                try:
                    res = await reload_fn()
                    if res.loaded:
                        parts_msg.append(f"plugins: {', '.join(res.loaded)}")
                    if res.prompts:
                        parts_msg.append(f"prompts: {', '.join(res.prompts)}")
                    for err in res.errors:
                        await self._apply_actions(
                            self.state.add_notice(
                                f"Plugin error ({err.source}): {err.error}", level="error"
                            )
                        )
                except Exception as exc:
                    await self._apply_actions(
                        self.state.add_notice(f"Plugin reload failed: {exc}", level="error")
                    )

            # Always reload & cleanly replace local TUI customizations even if core reported errors.
            custom_res = self.customizations.reload()
            self.customizations.apply_to_app(self)
            if custom_res.components:
                parts_msg.append(f"tui a2ui: {', '.join(custom_res.components)}")
            if custom_res.themes:
                parts_msg.append(f"tui themes: {', '.join(custom_res.themes)}")
            if custom_res.styles:
                parts_msg.append(f"tui css: {len(custom_res.styles)}")
            if custom_res.keybindings:
                parts_msg.append(f"tui keys: {custom_res.keybindings}")
            for err in self.customizations.errors:
                await self._apply_actions(
                    self.state.add_notice(
                        f"TUI customization error ({err.source}): {err.error}", level="error"
                    )
                )

            self._sync_status_chips_from_transport()
            summary = "Reloaded " + " · ".join(parts_msg) if parts_msg else "Reloaded (nothing found)"
            await self._apply_actions(self.state.add_notice(summary))
            return

        if cmd == "/trace":
            await self._dismiss_welcome()
            st = telemetry_status()
            lines = [
                f"OTel: {'active' if st['otel_active'] else 'disabled'} "
                f"(service={st['service_name']}, project={st['project_name']})"
            ]
            if self._last_trace_id:
                lines.append(f"Last trace_id: {self._last_trace_id}")
            else:
                lines.append("Last trace_id: (no traced turn yet)")
            if st.get("viewer_url"):
                lines.append(f"Viewer: {st['viewer_url']}")
            if st.get("log_file"):
                lines.append(f"Log file: {st['log_file']}")
            await self._apply_actions(self.state.add_notice("\n  ".join(lines)))
            return

        if cmd == "/logs":
            await self._dismiss_welcome()
            limit = 15
            if arg.isdigit():
                limit = max(1, min(int(arg), 100))
            entries = read_recent_logs(limit=limit)
            if not entries:
                await self._apply_actions(self.state.add_notice("No log entries recorded yet"))
                return
            lines = []
            for e in entries:
                ts = e.ts.astimezone().strftime("%H:%M:%S")
                tr = f" [{e.trace_id[:8]}]" if e.trace_id else ""
                lines.append(f"{ts} {e.level:<5} {e.layer:<6}{tr} {e.msg}")
            await self._apply_actions(
                self.state.add_notice(f"Recent logs ({len(entries)}):\n  " + "\n  ".join(lines))
            )
            return

        if cmd == "/copy":
            last = self.state.last_assistant_text
            if not last:
                await self._apply_actions(
                    self.state.add_notice("No assistant response to copy yet", level="warning")
                )
            else:
                self.copy_to_clipboard(last)
                await self._apply_actions(
                    self.state.add_notice(f"Copied last response ({len(last):,} chars)")
                )
            return

        if cmd == "/model":
            if not arg:
                await self._open_model_picker()
                return
            await self._switch_model(arg)
            return

        if cmd == "/effort":
            if not arg:
                await self._open_effort_picker()
                return
            await self._set_reasoning_effort(arg)
            return

        if cmd == "/resume":
            if not arg:
                await self._open_resume_picker(all_workspaces=False)
                return
            await self._perform_resume(arg)
            return

        if cmd == "/fork":
            await self._dismiss_welcome()
            fork_fn = getattr(self.transport, "fork_session", None)
            if not callable(fork_fn):
                await self._apply_actions(
                    self.state.add_notice(
                        "Session forking is not supported on this transport", level="warning"
                    )
                )
                return
            try:
                summary, _snapshot = await fork_fn(title=arg or None)
            except Exception as exc:
                await self._apply_actions(
                    self.state.add_notice(f"Could not fork session: {exc}", level="error")
                )
                return
            self.state.active_thread_id = self.transport.thread_id
            await self._apply_actions(self.state.hydrate_surfaces(None))
            await self._restart_remote_background_events()
            get_surfaces_fn = getattr(self.transport, "get_surfaces", None)
            if callable(get_surfaces_fn):
                try:
                    proj = await get_surfaces_fn()
                    await self._apply_actions(self.state.hydrate_surfaces(proj))
                except Exception:
                    pass
            await self._apply_actions(
                self.state.add_notice(
                    f"Forked into new session {summary.session_id[:8]} "
                    f"({summary.message_count} msgs · {summary.title or 'untitled'})"
                )
            )
            return

        if cmd == "/tree":
            await self._open_tree_picker()
            return

        if cmd == "/compact":
            await self._dismiss_welcome()
            if self._is_busy:
                await self._apply_actions(
                    self.state.add_notice("Cannot compact while a turn is running", level="warning")
                )
                return
            compact_fn = getattr(self.transport, "compact", None)
            if not callable(compact_fn):
                await self._apply_actions(
                    self.state.add_notice("Compaction is not supported on this transport", level="warning")
                )
                return
            await self._apply_actions(self.state.add_notice("Compacting conversation history…"))
            try:
                result, snapshot = await compact_fn(focus=arg or None)
            except Exception as exc:
                await self._apply_actions(
                    self.state.add_notice(f"Compaction failed: {exc}", level="error")
                )
                return
            self._reset_usage()
            actions = self.state.apply(snapshot)
            await self._apply_actions(actions)
            projection = self.state.cached_surface_projection()
            authoritative = False
            get_surfaces = getattr(self.transport, "get_surfaces", None)
            if callable(get_surfaces):
                try:
                    latest = await get_surfaces()
                    if isinstance(latest, dict) and latest.get("canvasRev", -1) >= self.state.canvas_rev:
                        projection = latest
                        authoritative = True
                except Exception:
                    pass
            await self._apply_actions(self.state.hydrate_surfaces(projection, authoritative=authoritative))
            msg = (
                f"Compacted {result.before_messages} → {result.after_messages} msgs "
                f"(~{result.before_tokens:,} → ~{result.after_tokens:,} tokens)"
                if result.compacted
                else "History is already compact"
            )
            await self._apply_actions(self.state.add_notice(msg))
            return

        if cmd == "/export":
            await self._dismiss_welcome()
            export_fn = getattr(self.transport, "export_transcript", None)
            if not callable(export_fn):
                await self._apply_actions(
                    self.state.add_notice("Export is not supported on this transport", level="warning")
                )
                return
            fmt = "jsonl" if arg.lower().endswith(".jsonl") or arg.lower() == "jsonl" else "html"
            try:
                content, _mime, default_name = await export_fn(fmt=fmt)
            except Exception as exc:
                await self._apply_actions(
                    self.state.add_notice(f"Export failed: {exc}", level="error")
                )
                return
            target = (
                Path(arg).expanduser()
                if arg and arg.lower() not in ("html", "jsonl")
                else (self.workspace_dir / default_name)
            )
            if not target.is_absolute():
                target = (self.workspace_dir / target).resolve()
            try:
                target.write_text(content, encoding="utf-8")
            except OSError as exc:
                await self._apply_actions(self.state.add_notice(f"Export failed: {exc}", level="error"))
                return
            await self._apply_actions(
                self.state.add_notice(f"Exported transcript ({fmt.upper()}) to {target}")
            )
            return

        if cmd == "/sessions":
            await self._dismiss_welcome()
            list_fn = getattr(self.transport, "list_sessions", None)
            tokens = arg.split()
            all_ws = "--all" in tokens
            query_text = " ".join(t for t in tokens if t != "--all").strip() or None
            sessions = (
                await list_fn(all_workspaces=all_ws, query=query_text, limit=15)
                if callable(list_fn)
                else []
            )
            if not sessions:
                await self._apply_actions(self.state.add_notice("No saved sessions found"))
                return
            lines = [
                f"{s.session_id[:8]}  {s.updated_at.astimezone().strftime('%m-%d %H:%M')}  "
                f"{s.model}  ({s.message_count} msgs)  {s.title or '(untitled)'}"
                for s in sessions
            ]
            await self._apply_actions(
                self.state.add_notice("Saved sessions (use /resume to load):\n  " + "\n  ".join(lines))
            )
            return

        if cmd == "/mode":
            if not arg:
                current = getattr(self.transport, "permission_mode", self._permission_mode)
                await self._apply_actions(
                    self.state.add_notice(f"Permission mode: {current}")
                )
                return
            if arg not in _VALID_PERMISSION_MODES:
                await self._apply_actions(
                    self.state.add_notice("Expected /mode full | auto | read-only", level="error")
                )
                return
            mode = cast("PermissionMode", arg)
            try:
                if isinstance(self.transport, HttpAGUITransport):
                    mode = await self.transport.switch_permission_mode(mode)
                elif isinstance(self.transport, InProcessAGUITransport):
                    self.transport.set_permission_mode(mode)
                else:
                    await self._apply_actions(
                        self.state.add_notice(
                            "Permission mode is not supported by this transport", level="warning"
                        )
                    )
                    return
            except Exception as exc:
                await self._apply_actions(
                    self.state.add_notice(f"Could not update permission mode: {exc}", level="error")
                )
                return
            self._permission_mode = mode
            self.query_one(StatusFooter).permission_mode = mode
            self._sync_composer_mode()
            await self._apply_actions(self.state.add_notice(f"Permission mode set to {mode}"))
            return

        # Delegate unknown slash commands (including core `/plugins`, `/perf`, `/trust`) to `ara-core`.
        core_cmd_names = {c.name.lower() for c in self.core_commands()}
        exec_fn = getattr(self.transport, "execute_command", None)
        if cmd in core_cmd_names and callable(exec_fn):
            self._spawn_extension_stream(lambda: exec_fn(raw), label=f"Command {cmd}")
            if cmd == "/plugins" and (
                self.customizations.a2ui_components
                or self.customizations.themes
                or self.customizations.css_blocks
                or self.customizations.keybindings
            ):
                bits: list[str] = []
                if self.customizations.a2ui_components:
                    bits.append("a2ui:" + ",".join(sorted(self.customizations.a2ui_components)))
                if self.customizations.themes:
                    bits.append("themes:" + ",".join(sorted(self.customizations.themes)))
                if self.customizations.css_blocks:
                    bits.append(f"css:{len(self.customizations.css_blocks)}")
                if self.customizations.keybindings:
                    bits.append(f"keys:{len(self.customizations.keybindings)}")
                await self._apply_actions(
                    self.state.add_notice(f"[tui customizations] {', '.join(bits)}")
                )
            return

        await self._apply_actions(
            self.state.add_notice(f"Unknown command: {cmd} (try /help)", level="warning")
        )

    # --- Inline Pickers (`/model`, `/resume`) ---

    async def _switch_model(self, model_ref: str) -> None:
        try:
            switch_fn = getattr(self.transport, "switch_model", None)
            if callable(switch_fn):
                new_label = await switch_fn(model_ref)
            else:
                new_label = self.transport.set_model(model_ref)
        except Exception as exc:
            await self._apply_actions(
                self.state.add_notice(f"Could not switch model: {exc}", level="error")
            )
            return
        footer = self.query_one(StatusFooter)
        footer.model_label = new_label
        footer.reasoning_effort = getattr(self.transport, "reasoning_effort", footer.reasoning_effort)
        footer.context_window = self.transport.context_window
        pretty = format_model_display_name(new_label)
        if self._welcome is not None:
            self._welcome.update_metadata(None, new_label, pretty)
        await self._apply_actions(self.state.add_notice(f"Switched model to {pretty}"))

    async def _set_reasoning_effort(self, raw: str | None) -> None:
        try:
            normalized = normalize_reasoning_effort(raw)
            if isinstance(self.transport, HttpAGUITransport):
                applied = await self.transport.switch_reasoning_effort(normalized)
            elif isinstance(self.transport, InProcessAGUITransport):
                applied = self.transport.set_reasoning_effort(normalized)
            else:
                await self._apply_actions(
                    self.state.add_notice(
                        "Reasoning effort is not supported by this transport", level="warning"
                    )
                )
                return
        except Exception as exc:
            await self._apply_actions(
                self.state.add_notice(f"Could not set reasoning effort: {exc}", level="error")
            )
            return
        self.query_one(StatusFooter).reasoning_effort = applied
        await self._apply_actions(
            self.state.add_notice(f"Reasoning effort set to {format_reasoning_effort(applied)}")
        )

    async def _open_effort_picker(self) -> None:
        current = getattr(self.transport, "reasoning_effort", None)
        choices: tuple[tuple[str, str, str], ...] = (
            ("default", "Default", "Model or agent default"),
            ("none", "None", "Disable extended reasoning"),
            ("minimal", "Minimal", "Lightest reasoning pass"),
            ("low", "Low", "Fast, brief thinking"),
            ("medium", "Medium", "Balanced speed and depth"),
            ("high", "High", "Deep multi-step reasoning"),
            ("xhigh", "Extra", "Extended deep reasoning"),
            ("max", "Max", "Maximum reasoning budget"),
        )
        options: list[PickerOption] = []
        for wire, label, desc in choices:
            is_active = (wire == "default" and current is None) or (wire == current)
            detail = f"active · {desc}" if is_active else desc
            options.append(
                PickerOption(
                    value=wire,
                    label=label,
                    detail=detail,
                    search_text=f"{wire} {label} {desc}",
                )
            )
        picker = self.query_one(InlinePickerPanel)
        picker.open_picker(
            kind="effort",
            title="Reasoning Effort",
            subtitle=f"current: {format_reasoning_effort(current)}",
            options=options,
            placeholder="Filter levels (default, none, minimal, low, medium, high, extra, max)…",
            hint="↑↓ move · enter apply · esc cancel",
        )

    def _model_choices_to_options(self, choices: list[Any]) -> list[PickerOption]:
        active = self.transport.model_label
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

    async def _open_model_picker(self) -> None:
        picker = self.query_one(InlinePickerPanel)
        active = self.transport.model_label

        initial_options: list[PickerOption] = []
        if self._cached_models is not None:
            initial_options = self._model_choices_to_options(self._cached_models)
        elif active:
            initial_options = [
                PickerOption(value=active, label=active, detail="active", search_text=active)
            ]

        discover_fn = getattr(self.transport, "discover_models", None)
        subtitle = f"current: {active}" if self._cached_models is not None else "discovering signed-in providers…"
        picker.open_picker(
            kind="model",
            title="Select Model",
            subtitle=subtitle,
            options=initial_options,
            placeholder="Filter models (e.g. claude, chatgpt, x, google-ai)…",
            hint="↑↓ move · enter switch · esc cancel",
        )

        if self._cached_models is None and callable(discover_fn):
            if self._model_discovery_task is None or self._model_discovery_task.done():
                async def _fetch() -> None:
                    try:
                        found = await discover_fn()
                    except Exception:
                        return
                    self._cached_models = list(found)
                    if picker.is_open and picker.kind == "model":
                        picker.update_options(
                            self._model_choices_to_options(self._cached_models),
                            title="Select Model",
                            subtitle=f"current: {self.transport.model_label} · {len(self._cached_models)} models",
                        )

                self._model_discovery_task = asyncio.create_task(
                    _fetch(), name="ara-tui-discover-models"
                )

    async def _open_resume_picker(self, *, all_workspaces: bool) -> None:
        self._resume_all_workspaces = all_workspaces
        list_fn = getattr(self.transport, "list_sessions", None)
        sessions = (
            await list_fn(all_workspaces=all_workspaces, limit=40)
            if callable(list_fn)
            else []
        )
        if not sessions and not all_workspaces and callable(list_fn):
            # Fall back smoothly if cwd has none but other workspaces do.
            any_sessions = await list_fn(all_workspaces=True, limit=40)
            if any_sessions:
                self._resume_all_workspaces = True
                sessions = any_sessions

        if not sessions:
            await self._apply_actions(
                self.state.add_notice("No saved sessions available to resume")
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

        scope_label = "all workspaces" if self._resume_all_workspaces else short_project_name(self.workspace_dir)
        picker = self.query_one(InlinePickerPanel)
        picker.open_picker(
            kind="resume",
            title="Resume Session",
            subtitle=f"{scope_label} ({len(options)})",
            options=options,
            placeholder="Filter sessions by title, model, or ID…",
            allow_scope_toggle=True,
            hint="↑↓ move · enter resume · tab toggle workspace · esc cancel",
        )

    async def _perform_resume(self, session_id: str) -> None:
        if self._is_busy:
            self._queued_prompts.clear()
            self.query_one(Composer).set_queue_count(0)
            await self._cancel_active_run()

        resume_fn = getattr(self.transport, "resume_session", None)
        if not callable(resume_fn):
            await self._apply_actions(
                self.state.add_notice("Session resume is not supported by this transport", level="warning")
            )
            return
        try:
            summary, snapshot = await resume_fn(session_id)
        except Exception as exc:
            await self._apply_actions(
                self.state.add_notice(f"Could not resume session: {exc}", level="error")
            )
            return
        await self._apply_resumed_snapshot(summary, snapshot)

    async def _perform_resume_latest(self) -> None:
        if self._is_busy:
            self._queued_prompts.clear()
            self.query_one(Composer).set_queue_count(0)
            await self._cancel_active_run()

        latest_fn = getattr(self.transport, "resume_latest", None)
        if not callable(latest_fn):
            return
        resumed = await latest_fn(all_workspaces=False)
        if resumed is None:
            await self._apply_actions(
                self.state.add_notice("No prior session in this workspace; starting fresh")
            )
            return
        summary, snapshot = resumed
        await self._apply_resumed_snapshot(summary, snapshot)

    def _reset_usage(self) -> None:
        self.state.usage = type(self.state.usage)()
        self.query_one(StatusFooter).usage = self.state.usage.model_copy()

    async def _apply_resumed_snapshot(self, summary: Any, snapshot: Any) -> None:
        self.state.active_thread_id = self.transport.thread_id
        await self._apply_actions(self.state.hydrate_surfaces(None))
        await self._dismiss_welcome()
        self._reset_usage()
        actions = self.state.apply(snapshot)
        await self._apply_actions(actions)
        get_surfaces_fn = getattr(self.transport, "get_surfaces", None)
        if callable(get_surfaces_fn):
            try:
                proj = await get_surfaces_fn()
                await self._apply_actions(self.state.hydrate_surfaces(proj))
            except Exception:
                pass
        await self._restart_remote_background_events()
        footers = self.query(StatusFooter)
        if footers:
            footers.first().model_label = self.transport.model_label
            footers.first().reasoning_effort = getattr(self.transport, "reasoning_effort", None)
            footers.first().context_window = self.transport.context_window
        pretty_model = format_model_display_name(summary.model)
        await self._apply_actions(
            self.state.add_notice(
                f"Resumed session {summary.session_id[:8]} ({summary.message_count} msgs · {pretty_model})"
            )
        )
        transcript = self.query_one("#transcript", VerticalScroll)
        transcript.scroll_end(animate=False)

    async def _open_tree_picker(self) -> None:
        list_turns_fn = getattr(self.transport, "list_turns", None)
        if not callable(list_turns_fn):
            await self._apply_actions(
                self.state.add_notice("Turn tree is not supported on this transport", level="warning")
            )
            return
        turns = await list_turns_fn()
        if not turns:
            await self._apply_actions(
                self.state.add_notice("No user turns in this session yet", level="warning")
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
        picker = self.query_one(InlinePickerPanel)
        picker.open_picker(
            kind="tree",
            title="Fork from turn",
            options=options,
            placeholder="Filter turns… (Enter forks at selected turn)",
        )

    @on(PickerSelected)
    async def _on_picker_selected(self, message: PickerSelected) -> None:
        self.query_one(Composer).editor.focus()
        if message.kind == "model":
            await self._switch_model(message.value)
        elif message.kind == "effort":
            await self._set_reasoning_effort(message.value)
        elif message.kind == "resume":
            await self._perform_resume(message.value)
        elif message.kind == "tree":
            fork_fn = getattr(self.transport, "fork_session", None)
            if callable(fork_fn):
                try:
                    turn_idx = int(message.value)
                    summary, snapshot = await fork_fn(turn_index=turn_idx)
                    await self._apply_resumed_snapshot(summary, snapshot)
                    await self._apply_actions(
                        self.state.add_notice(
                            f"Branched from Turn {turn_idx + 1} into session {summary.session_id[:8]}"
                        )
                    )
                except Exception as exc:
                    await self._apply_actions(
                        self.state.add_notice(f"Could not fork at turn: {exc}", level="error")
                    )

    @on(PickerCancelled)
    def _on_picker_cancelled(self, _message: PickerCancelled) -> None:
        self.query_one(Composer).editor.focus()

    @on(PickerToggleScope)
    async def _on_picker_toggle_scope(self, message: PickerToggleScope) -> None:
        if message.kind == "resume":
            try:
                await self._open_resume_picker(all_workspaces=not self._resume_all_workspaces)
            except (HTTPError, OSError) as exc:
                await self._apply_actions(self.state.add_notice(str(exc), level="error"))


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


def launch_tui(
    *,
    agent_name: str | None = None,
    model_override: str | None = None,
    url: str | None = None,
    token: str | None = None,
    permission_mode: str | None = None,
    initial_prompt: str | None = None,
    continue_session: bool = False,
    resume_session: str | None = None,
) -> None:
    """Entrypoint invoked by `ara` / `ara tui`."""
    load_dotenv_into_environ()
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

    settings = get_settings()
    tui_cfg = settings.tui
    resolved_agent = agent_name or settings.agent
    resolved_url = url or tui_cfg.url
    resolved_token = (
        token
        if token is not None
        else (tui_cfg.token.get_secret_value() if tui_cfg.token else None)
    )
    raw_mode = permission_mode or tui_cfg.permission_mode
    if raw_mode not in _VALID_PERMISSION_MODES:
        raise ValueError(
            f"Invalid permission mode {raw_mode!r}; expected full, auto, or read-only."
        )
    resolved_mode = cast("PermissionMode", raw_mode)

    workspace_dir = Path.cwd().resolve()
    configure_telemetry(
        service_name="ara-tui" if resolved_url else "ara",
        settings=settings.telemetry,
    )
    try:
        if resolved_url:
            transport: AGUITransport = HttpAGUITransport(resolved_url, token=resolved_token)
        else:
            from ara.main import load_bound_agent
            from ara.core.projects import ProjectRegistry
            from ara.state_paths import migrate_legacy_dbs, resolve_project_state_layout
            from ara.packages import resolve_agent_spec

            spec_path = resolve_agent_spec(resolved_agent, workspace_dir=workspace_dir)
            selected_model = model_override or settings.model
            layout = resolve_project_state_layout(workspace_dir)
            project_mode = ProjectRegistry().mode_for_workspace(workspace_dir)
            migrate_legacy_dbs(workspace_dir, layout)
            agent = load_bound_agent(
                spec_path, workspace_dir=workspace_dir, state_dir=layout.state_dir,
                mode=project_mode, model=selected_model,
            )
            transport = InProcessAGUITransport(
                agent,
                model=selected_model,
                workspace_dir=workspace_dir,
                permission_mode=resolved_mode,
                enable_persistence=True,
                project_mode=project_mode, state_dir=layout.state_dir,
                default_agent_spec_path=spec_path,
            )

        app = AraTuiApp(
            transport,
            workspace_dir=workspace_dir,
            expand_tools=tui_cfg.expand_tools,
            show_thinking=tui_cfg.show_thinking,
            permission_mode=resolved_mode,
            theme_name=tui_cfg.theme,
            initial_prompt=initial_prompt,
            continue_session=continue_session,
            resume_session=resume_session,
        )
        app.run()
    finally:
        shutdown_telemetry()
