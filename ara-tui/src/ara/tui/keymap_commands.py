"""Keymap-facing slash commands (`/keys`, `/edit`, `/queue`, `/clear-view`, `/actions`), the
generated `/help` key section, and the command-palette provider for keymap actions."""

from __future__ import annotations

import asyncio
import os
from functools import partial
from typing import TYPE_CHECKING, cast

from rich.markup import escape
from textual.command import DiscoveryHit, Hit, Hits, Provider

from ara.tui.keymap import Keymap, TmuxConflict, detect_tmux_root_conflicts

if TYPE_CHECKING:
    from ara.tui.app import AraTuiApp

_PAGE_JUMPS = tuple(f"canvas.page_{n}" for n in range(2, 10))

SHELL_AND_INPUT_HELP = """\

Shell Escape:
  !cmd                         Run shell command and attach output to next turn context
  !!cmd                        Run shell command display-only (not injected into context)

Keys (remap in [tui.keymap]; /keys shows sources & tmux conflicts):
  / or @ in composer           Live autocomplete for slash commands & workspace files
  Enter                        Submit prompt (or steer mid-run while running)
  Ctrl+V / Cmd+V / Right-click Paste screenshots, files, or text from clipboard"""


def render_keys_help(keymap: Keymap) -> str:
    """`/help` key lines generated from the active keymap (page jumps folded into one row)."""
    lines = [SHELL_AND_INPUT_HELP]
    for binding in keymap.bindings:
        if binding.id in _PAGE_JUMPS:
            continue
        labels = ", ".join(keymap.labels(binding.id))
        if not labels:
            continue
        if binding.id == "canvas.page_1":
            labels, desc = labels.replace(" 1", " 1…9"), "Jump to Canvas page 1…9"
        else:
            desc = binding.action.description
        lines.append(f"  {labels:<28} {desc}")
    return "\n".join(lines)


async def read_tmux_root_keys() -> str:
    """Return `tmux list-keys -T root` output (raises `OSError` / `TimeoutError` on failure)."""
    proc = await asyncio.create_subprocess_exec(
        "tmux", "list-keys", "-T", "root",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=3.0)
    except TimeoutError:
        proc.kill()
        raise
    if proc.returncode != 0:
        raise OSError(err.decode("utf-8", "replace").strip() or f"tmux exited {proc.returncode}")
    return out.decode("utf-8", "replace")


def render_keys_table(keymap: Keymap, issues: tuple[str, ...] = ()) -> str:
    rows = keymap.rows()
    width = max(len(r.action_id) for r in rows)
    lines = [f"Effective keymap ({len(rows)} actions · action  keys  [source]  description):"]
    for row in rows:
        lines.append(f"  {row.action_id:<{width}}  {row.keys:<30} [{row.source}]  {row.description}")
    if hint := keymap.leader_hint():
        lines.append(f"\nLeader: {hint}")
    if issues:
        lines.append("\nKeymap issues:")
        lines.extend(f"  {msg}" for msg in issues)
    return "\n".join(lines)


def render_tmux_conflicts(conflicts: list[TmuxConflict]) -> str:
    if not conflicts:
        return "tmux: no root-table (bind -n) bindings shadow Ara keys"
    lines = [f"tmux: {len(conflicts)} root-table binding(s) swallow Ara keys before Ara sees them:"]
    for c in conflicts:
        lines.append(f"  {c.tmux_key} ({c.key}) shadows {c.action_id}  [tmux: {c.tmux_command}]")
    lines.append("  Remap these actions in [tui.keymap] (e.g. use the Ctrl+X leader) or unbind them in tmux.")
    return "\n".join(lines)


async def cmd_keys(app: AraTuiApp, _arg: str) -> None:
    await app._dismiss_welcome()
    text = render_keys_table(app.keymap, app._keys.issues)
    level = "info"
    if os.environ.get("TMUX"):
        try:
            conflicts = detect_tmux_root_conflicts(app.keymap.effective_direct_keys(), await read_tmux_root_keys())
            text += "\n\n" + render_tmux_conflicts(conflicts)
            level = "warning" if conflicts else "info"
        except (OSError, TimeoutError) as exc:
            text += f"\n\ntmux: could not list root keys ({exc})"
    await app._apply_actions(app.state.add_notice(text, level=level))


async def cmd_edit(app: AraTuiApp, _arg: str) -> None:
    await app.run_keymap_action("composer.external_editor")


async def cmd_queue(app: AraTuiApp, arg: str) -> None:
    if arg:
        await app._submit_user_input(arg, mode="followUp")
        return
    count = len(app._queued_prompts)
    hint = app.key_hint("composer.queue", "/queue <text>")
    await app._apply_actions(
        app.state.add_notice(f"{count} queued follow-up(s) · {hint} queues the draft while running")
    )


async def cmd_clear_view(app: AraTuiApp, _arg: str) -> None:
    await app.action_clear_view()


async def cmd_actions(app: AraTuiApp, _arg: str) -> None:
    app.open_command_palette()


KEYMAP_COMMAND_HANDLERS = {
    "/keys": cmd_keys,
    "/edit": cmd_edit,
    "/queue": cmd_queue,
    "/clear-view": cmd_clear_view,
    "/actions": cmd_actions,
}


class KeymapActionsProvider(Provider):
    """Command palette entries for keymap actions (Canvas, layout, editor, queue, recall, …)."""

    def _entries(self, app: AraTuiApp) -> list[tuple[str, str, str]]:
        km = app.keymap
        out: list[tuple[str, str, str]] = []
        for binding in km.bindings:
            if not binding.action.palette:
                continue
            keys = ", ".join(km.labels(binding.id))
            help_text = f"{binding.action.description}" + (f" ({keys})" if keys else "")
            out.append((binding.action.palette, help_text, binding.id))
        return out

    async def discover(self) -> Hits:
        app = cast("AraTuiApp", self.app)
        for title, help_text, action_id in self._entries(app):
            yield DiscoveryHit(title, partial(app.run_keymap_action, action_id), help=escape(help_text))

    async def search(self, query: str) -> Hits:
        app = cast("AraTuiApp", self.app)
        matcher = self.matcher(query)
        for title, help_text, action_id in self._entries(app):
            score = matcher.match(f"{title} {help_text}")
            if score > 0:
                yield Hit(score, matcher.highlight(title), partial(app.run_keymap_action, action_id), help=escape(help_text))
