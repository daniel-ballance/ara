"""Keymap dispatch for `AraTuiApp`: pre-widget key routing, `Ctrl+X` leader chords, layered Escape.

Keys are routed here from `AraTuiApp.on_event` *before* the focused widget sees them, so global
actions (e.g. `canvas.toggle` on `ctrl+g`) can never be swallowed by `PromptTextArea`. Handlers
return `False` when their context condition does not hold (e.g. `tab` with an idle composer),
letting the key fall through to normal Textual handling (focus traversal, suggestions, typing).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

from textual import events
from textual.timer import Timer
from textual.widgets import Input, TextArea

from ara.tui.keymap import CUSTOM_PREFIX, Keymap, Scope, build_keymap, key_label, normalize_key
from ara.tui.models import InterruptDecision
from ara.tui.widgets import (
    ActivityBar,
    ApprovalCard,
    AskUserCard,
    Composer,
    ComposerContextMenu,
    InlinePickerPanel,
    PromptTextArea,
    SuggestionPopup,
)

from ara.tui.widgets.canvas_confirm import CanvasConfirmCard

if TYPE_CHECKING:
    from ara.tui.app import AraTuiApp

logger = logging.getLogger("ara.tui.keys")
Origin = Literal["key", "leader", "palette", "command"]
KeymapLoader = Callable[[], Mapping[str, Any]]
_ESCAPE_OWNERS = (ApprovalCard, AskUserCard, CanvasConfirmCard, InlinePickerPanel, ComposerContextMenu)


def event_keys(event: events.Key) -> list[str]:
    """Canonical key names for a Textual key event and its aliases (modifier order normalized)."""
    out: list[str] = []
    for raw in (event.key, *event.aliases):
        try:
            out.append(normalize_key(raw))
        except ValueError:
            out.append(raw)
    return list(dict.fromkeys(out))


def load_config_keymap() -> Mapping[str, Any]:
    """Read `[tui.keymap]` from layered settings (`~/.config/ara/config.toml`, `.ara.toml`, env)."""
    from ara.settings import TuiSettings

    return dict(TuiSettings().keymap)


class KeymapController:
    """Owns the effective keymap, leader-chord state, and all keymap action handlers."""

    def __init__(self, app: AraTuiApp, *, loader: KeymapLoader | None = None) -> None:
        self._app = app
        self._loader = loader or load_config_keymap
        self.keymap: Keymap = Keymap.defaults()
        self.issues: tuple[str, ...] = ()
        self.leader_active = False
        self._flash_timer: Timer | None = None
        self._leader_timer: Timer | None = None
        self._last_ctrl_c_at = 0.0
        self._handlers: dict[str, Callable[[Origin], Awaitable[bool]]] = {
            "app.leader": self._start_leader,
            "canvas.toggle": self._simple(lambda: app.action_toggle_canvas()),
            "composer.external_editor": self._simple(lambda: app._turns.open_external_editor()),
            "composer.newline": self._newline,
            "composer.history": self._simple(self._history),
            "composer.queue": self._queue,
            "composer.recall_queued": self._recall,
            "composer.effort_cycle": self._simple(lambda: app._pickers.cycle_effort()),
            "view.toggle_tools": self._simple(app.action_toggle_tools),
            "view.toggle_thinking": self._simple(app.action_toggle_thinking),
            "view.clear": self._simple(lambda: app.action_clear_view()),
            "app.palette": self._simple(app.open_command_palette),
            "app.interrupt": self._interrupt,
            "app.dismiss": self._dismiss,
            "canvas.page_prev": self._simple(lambda: app._canvas.step_page(-1)),
            "canvas.page_next": self._simple(lambda: app._canvas.step_page(1)),
            "canvas.follow_toggle": self._simple(app.action_canvas_follow_toggle),
            "canvas.layout_cycle": self._simple(app.action_canvas_layout_cycle),
            "app.keys": self._simple(lambda: app.execute_slash_command("/keys")),
        }
        for n in range(1, 10):
            self._handlers[f"canvas.page_{n}"] = self._simple(lambda n=n: app._canvas.goto_page(n))

    # --- Build / reload ---

    def rebuild(self, customization: Sequence[tuple[str, str, str]] = ()) -> list[str]:
        """Rebuild from defaults -> customization -> `[tui.keymap]`; keep last valid keymap on errors."""
        try:
            overrides = self._loader()
        except Exception as exc:  # Invalid TOML / settings: keep the last valid keymap.
            self.issues = (f"[config] could not read [tui.keymap]: {exc}",)
            return list(self.issues)
        build = build_keymap(customization, overrides)
        self.issues = tuple(build.messages)
        if not build.fatal:
            self.keymap = build.keymap
        self.cancel_leader()
        self.refresh_hints()
        return build.errors

    # --- Dispatch ---

    async def dispatch(self, event: events.Key) -> bool:
        """Route a raw key event; return `True` when consumed (never forwarded to widgets)."""
        app = self._app
        if len(app.screen_stack) > 1:  # Modal screens (palette, dialogs) own their input.
            self.cancel_leader()
            return False
        if self.leader_active:
            await self._handle_leader_key(event)
            return True
        for alias in event_keys(event):
            for binding in self.keymap.direct(alias):
                if self._in_scope(binding.action.scope) and await self.run(binding.id, "key"):
                    return True
        return False

    async def run(self, action_id: str, origin: Origin = "palette") -> bool:
        """Run a keymap action by ID (keys, leader chords, palette, slash commands)."""
        handler = self._handlers.get(action_id)
        if handler is not None:
            return await handler(origin)
        if action_id.startswith(CUSTOM_PREFIX) and (binding := self.keymap.get(action_id)) is not None:
            await self._app.run_action(binding.action.target)
            return True
        return False

    def _in_scope(self, scope: Scope) -> bool:
        focused = self._app.focused
        if scope == "composer":
            return isinstance(focused, PromptTextArea)
        if scope == "canvas":
            return (
                self._app._canvas.canvas_open
                and focused is not None
                and not isinstance(focused, (Input, TextArea))
                and any(node.id == "canvas-view" for node in focused.ancestors_with_self)
            )
        return True

    @staticmethod
    def _simple(fn: Callable[[], Any]) -> Callable[[Origin], Awaitable[bool]]:
        async def _run(_origin: Origin) -> bool:
            result = fn()
            if isinstance(result, Awaitable):
                await result
            return True

        return _run

    # --- Leader chord mode ---

    async def _start_leader(self, _origin: Origin) -> bool:
        if not self.keymap.leader_key:
            return False
        self.leader_active = True
        self._stop_leader_timer()
        self._leader_timer = self._app.set_timer(5.0, self.cancel_leader)
        self._show_hint(self.keymap.leader_hint(), timeout=None)
        return True

    def _stop_leader_timer(self) -> None:
        if self._leader_timer is not None:
            self._leader_timer.stop()
            self._leader_timer = None

    def cancel_leader(self) -> None:
        self._stop_leader_timer()
        if self.leader_active:
            self.leader_active = False
            self._show_hint("", timeout=None)

    async def _handle_leader_key(self, event: events.Key) -> None:
        self.leader_active = False
        self._stop_leader_timer()
        if event.key in ("escape", "ctrl+c"):
            self._show_hint(f"{key_label(self.keymap.leader_key or 'ctrl+x')} cancelled", timeout=1.0)
            return
        binding = next((b for a in event_keys(event) if (b := self.keymap.chord(a))), None)
        if binding is None:
            self._show_hint(f"{self.keymap.chord_label(event.key)} is not bound · /keys lists chords", timeout=1.5)
            return
        self._show_hint("", timeout=None)
        await self.run(binding.id, "leader")

    def _show_hint(self, text: str, *, timeout: float | None) -> None:
        if self._flash_timer is not None:
            self._flash_timer.stop()
            self._flash_timer = None
        if bars := self._app.query(ActivityBar):
            bars.first().hint = text
            if text and timeout is not None:
                self._flash_timer = self._app.set_timer(timeout, lambda: self._show_hint("", timeout=None))

    # --- Composer actions ---

    def _composer(self) -> Composer:
        return self._app.query_one(Composer)

    def _history(self) -> None:
        history = self._composer().editor.recent_prompts()
        if history:
            self._app._pickers.open_history_picker(history)
        else:
            self._show_hint("No previous prompts yet", timeout=1.5)

    async def _newline(self, _origin: Origin) -> bool:
        editor = self._composer().editor
        editor.insert("\n")
        return True

    async def _queue(self, origin: Origin) -> bool:
        composer = self._composer()
        editor = composer.editor
        has_draft = bool(editor.text.strip() or composer.attachments)
        if origin == "key":
            suggestions = editor.suggestions_open and editor.text == editor.suggestion_text
            if not (self._app._is_busy and has_draft) or suggestions:
                return False
        if not editor.submit_draft("followUp"):
            self._app.notify("Nothing to queue — type a follow-up first", timeout=1.5)
        return True

    async def _recall(self, origin: Origin) -> bool:
        composer = self._composer()
        if origin == "key" and (composer.editor.text or not self._app._queued_prompts):
            return False
        if not self._app._queued_prompts:
            self._app.notify("No queued prompts to recall", timeout=1.5)
            return True
        await self._app._turns.withdraw_queued()
        return True

    # --- Escape / Ctrl+C ---

    async def _dismiss(self, _origin: Origin) -> bool:
        focused = self._app.focused
        if focused is not None and any(isinstance(n, _ESCAPE_OWNERS) for n in focused.ancestors_with_self):
            return False  # Focused picker / card / menu handles its own Escape binding.
        return await self.dismiss_layer()

    async def dismiss_layer(self) -> bool:
        """Dismiss exactly one layer: popup/picker -> interrupt card -> Canvas -> shell/run."""
        app = self._app
        editor = self._composer().editor
        if app._clipboard_controller.close_context_menu():
            editor.focus()
            return True
        if app.query_one(SuggestionPopup).is_open:
            app._pickers.hide_suggestions()
            return True
        if (picker := app.query_one(InlinePickerPanel)).is_open:
            picker.close_picker()
            editor.focus()
            return True
        if await self._dismiss_interrupt_card():
            return True
        if await app._canvas.actions.interrupt():
            return True
        if app._canvas.canvas_open and not app._canvas.layout.canvas_first:
            app._canvas.set_canvas_open(False)
            editor.focus()
            return True
        return await self._cancel_work()

    async def _dismiss_interrupt_card(self) -> bool:
        app = self._app
        card = app._active_interrupt_card
        if isinstance(card, (AskUserCard, CanvasConfirmCard)):
            card.action_cancel()
            return True
        if not (isinstance(card, ApprovalCard) and app.state.pending_interrupts):
            return False
        decisions = [
            InterruptDecision(interrupt_id=intr.id, approved=False, cancelled=True)
            for intr in app.state.pending_interrupts
        ]
        await app._remove_active_card()
        app.state.clear_pending_interrupts()
        await app._apply_actions(app.state.add_notice("approval cancelled", level="warning"))
        self._composer().editor.focus()
        await app._turns.start_run(prompt=None, resume=decisions)
        return True

    async def _cancel_work(self) -> bool:
        app = self._app
        if app._turns.inline_shell_task is not None:
            await app._turns.cancel_inline_shell()
            await app._apply_actions(app.state.add_notice("Shell command cancelled", level="warning"))
            await app._drain_queue_if_ready()
            return True
        if app._is_busy:
            await app._cancel_active_run()
            self._composer().editor.focus()
            await app._drain_queue_if_ready()
            return True
        return False

    async def _interrupt(self, _origin: Origin) -> bool:
        app = self._app
        focused = app.focused
        if isinstance(focused, (TextArea, Input)) and focused.selected_text:
            app.copy_to_clipboard(focused.selected_text)
            return True
        if app._is_busy:
            if await self._dismiss_interrupt_card():
                return True
            if await app._canvas.actions.interrupt():
                return True
            await self._cancel_work()
            return True
        composer = self._composer()
        if composer.editor.text or composer.attachments:
            composer.editor.clear()
            composer.clear_attachments()
            return True
        now = time.monotonic()
        if now - self._last_ctrl_c_at < 1.5:
            app.exit()
            return True
        self._last_ctrl_c_at = now
        app.notify(f"Press {self.keymap.hint('app.interrupt', fallback='Ctrl+C')} again to quit", timeout=1.5)
        return True

    # --- Dynamic hints ---

    def refresh_hints(self) -> None:
        """Push keymap-derived hint strings into welcome, activity bar, composer, and Canvas chrome."""
        app = self._app
        if not app.screen_stack:
            return
        km = self.keymap
        if app._welcome is not None:
            app._welcome.set_hints(self.welcome_hints())
        if bars := app.query(ActivityBar):
            bars.first().running_hint = (
                f"enter steers · {km.hint('composer.queue', lower=True, fallback='/queue')} queues · "
                f"{km.hint('app.dismiss', lower=True, fallback='ctrl+c')} stops"
            )
        if composers := app.query(Composer):
            composers.first().set_key_hints(
                queue=km.hint("composer.queue", fallback="/queue"),
                recall=km.hint("composer.recall_queued", fallback="palette"),
                effort=km.hint("composer.effort_cycle", fallback="/effort"),
            )
            app._sync_composer_mode()
        app._canvas.sync_footer_chips()
        if app._canvas.canvas_open:
            app.call_later(app._canvas.refresh_canvas_pane)

    def welcome_hints(self) -> list[tuple[str, str]]:
        km = self.keymap
        bits = [("enter", "send")]
        for action_id, label in (
            ("composer.newline", "newline"), ("composer.history", "history"),
            ("app.palette", "palette"), ("canvas.toggle", "canvas"), ("view.toggle_tools", "tools"),
            ("view.toggle_thinking", "thinking"),
        ):
            if hint := km.hint(action_id, lower=True):
                bits.append((hint, label))
        if km.leader_key:
            bits.append((key_label(km.leader_key).lower(), "more"))
        return [*bits, ("/keys", "shortcuts"), ("/help", "guide")]
