"""Two-zone Pi-style reactive status footer for Ara's Textual TUI."""

from __future__ import annotations

import subprocess
from pathlib import Path

from rich.markup import escape
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.reactive import reactive
from textual.widgets import Static

from ara.core import StatusChip, format_reasoning_effort
from ara.providers import format_model_display_name
from ara.tui.models import UsageTotals
from ara.tui.terminal import sanitize_terminal

_TONE_COLOR: dict[str, str] = {
    "muted": "$text-muted",
    "info": "$primary",
    "accent": "$accent",
    "success": "$success",
    "warning": "$warning",
    "error": "$error",
}


class StatusFooter(Horizontal):
    """Split 2-zone footer: `branch  project` on the left, protected `chips · model · mode · meter` on the right."""

    DEFAULT_CLASSES = "status-footer"

    running: reactive[bool] = reactive(False)
    model_label: reactive[str] = reactive("default")
    reasoning_effort: reactive[str | None] = reactive(None)
    context_window: reactive[int | None] = reactive(None)
    permission_mode: reactive[str] = reactive("auto")
    usage: reactive[UsageTotals] = reactive(UsageTotals)
    status_chips: reactive[tuple[StatusChip, ...]] = reactive(())

    def __init__(
        self,
        *,
        workspace_dir: Path,
        model_label: str,
        reasoning_effort: str | None = None,
        context_window: int | None = None,
        permission_mode: str = "auto",
    ) -> None:
        super().__init__()
        self.workspace_dir = workspace_dir.resolve()
        self.branch = detect_git_branch(self.workspace_dir)
        self.project_label = short_project_name(self.workspace_dir)
        self._left = Static("", id="footer-left", classes="footer-left")
        self._right = Static("", id="footer-right", classes="footer-right")
        self.model_label = model_label
        self.reasoning_effort = reasoning_effort
        self.context_window = context_window
        self.permission_mode = permission_mode

    def compose(self) -> ComposeResult:
        left_text, right_text = self._build_markup()
        self._left.update(left_text)
        self._right.update(right_text)
        yield self._left
        yield self._right

    def on_mount(self) -> None:
        self.call_after_refresh(self._sync)

    def on_resize(self) -> None:
        self._sync()

    def watch_model_label(self, _value: str) -> None:
        self._sync()

    def watch_reasoning_effort(self, _value: str | None) -> None:
        self._sync()

    def watch_context_window(self, _value: int | None) -> None:
        self._sync()

    def watch_permission_mode(self, _value: str) -> None:
        self._sync()

    def watch_usage(self, _value: UsageTotals) -> None:
        self._sync()

    def watch_status_chips(self, _value: tuple[StatusChip, ...]) -> None:
        self._sync()

    def _build_markup(self) -> tuple[str, str]:
        left_parts: list[str] = []
        if self.branch:
            left_parts.append(f"[$text]{escape(_middle_truncate(self.branch, 28))}[/]")
        left_parts.append(f"[dim]{escape(self.project_label)}[/dim]")

        narrow = 0 < self.size.width < 60
        left_parts = [] if narrow else left_parts
        right_parts: list[str] = [] if narrow else [
            f"[{_TONE_COLOR.get(chip.tone, '$text-muted')}]{escape(sanitize_terminal(chip.label))}[/]"
            for chip in self.status_chips
        ]
        model = _short_model_name(self.model_label)
        if not narrow:
            right_parts.append(f"[dim]{escape(model)}[/dim]")
        if self.reasoning_effort is not None:
            right_parts.append(
                f"[$accent]{escape(format_reasoning_effort(self.reasoning_effort))}[/]"
            )
        if self.permission_mode != "auto":
            color = "$warning" if self.permission_mode == "read-only" else "$accent"
            right_parts.append(f"[{color}]{escape(self.permission_mode)}[/]")
        if self.context_window and self.usage.last_input_tokens > 0:
            pct = min(100, round(self.usage.last_input_tokens * 100 / self.context_window))
            right_parts.append(f"{pct}%" if narrow else _context_meter(pct))
        elif self.usage.total_tokens > 0:
            right_parts.append(f"[dim]{_fmt_tokens(self.usage.total_tokens)} tok[/dim]")

        if narrow and not right_parts:
            right_parts.append(escape(model))
        return "  ".join(left_parts), "  [dim]·[/dim]  ".join(right_parts)

    def _sync(self) -> None:
        if not self.is_mounted:
            return
        left_text, right_text = self._build_markup()
        self._left.update(left_text)
        self._right.update(right_text)


def short_project_name(path: Path) -> str:
    """Return a calm human project label rather than a generated worktree hash."""
    resolved = path.resolve()
    name = resolved.name
    # Worktree directories like `.t3/worktrees/ara/t3-4813fa01-...` should display `ara`.
    if resolved.parent.name and (
        name.startswith("t3-") or resolved.parent.parent.name == "worktrees"
    ):
        return resolved.parent.name
    try:
        rel = resolved.relative_to(Path.home().resolve())
        text = f"~/{rel}" if str(rel) != "." else "~"
    except ValueError:
        text = str(resolved)
    return _middle_truncate(text, 24)


def detect_git_branch(cwd: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def _short_model_name(model_label: str) -> str:
    if model_label.startswith("remote:"):
        return _middle_truncate(model_label, 30)
    if ":" not in model_label:
        return model_label
    return _middle_truncate(format_model_display_name(model_label), 34)


def _context_meter(pct: int) -> str:
    filled = max(1 if pct > 0 else 0, min(5, round(pct / 20)))
    empty = 5 - filled
    bar = f"{'━' * filled}{'─' * empty}"
    if pct >= 90:
        return f"[$error]{bar} {pct}%[/]"
    if pct >= 70:
        return f"[$warning]{bar} {pct}%[/]"
    return f"[$text]{'━' * filled}[/][dim]{'─' * empty} {pct}%[/dim]"


def _middle_truncate(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    head = (max_len - 1) // 2
    tail = max_len - 1 - head
    return f"{text[:head]}…{text[-tail:]}"


def _fmt_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)
