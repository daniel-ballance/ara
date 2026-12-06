"""Declarative built-in slash command registry, command palette providers, and dispatcher."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, cast

from httpx2 import HTTPError
from rich.markup import escape
from textual.command import DiscoveryHit, Hit, Hits, Provider

from ara.telemetry import read_recent_logs, telemetry_status
from ara.tui.launch import VALID_PERMISSION_MODES
from ara.tui.widgets import Composer, StatusFooter, SuggestionItem

if TYPE_CHECKING:
    from pydantic_ai_harness.permissions import PermissionMode

    from ara.tui.app import AraTuiApp


@dataclass(frozen=True, slots=True)
class BuiltinCommand:
    """Single source of truth for a built-in TUI slash command."""

    name: str
    description: str
    usage: str = ""
    help_desc: str = ""
    in_help: bool = True

    @property
    def help_label(self) -> str:
        return f"{self.name} {self.usage}".strip()

    @property
    def resolved_help_desc(self) -> str:
        return self.help_desc or self.description


BUILTIN_COMMANDS: tuple[BuiltinCommand, ...] = (
    BuiltinCommand("/help", "Show keybindings and slash commands", help_desc="Show this help"),
    BuiltinCommand("/model", "Open interactive model picker (or /model <provider:name>)", "[provider:name]", "Open interactive model picker or switch model directly"),
    BuiltinCommand("/effort", "Open reasoning effort picker (or /effort <default|none|minimal|low|medium|high|extra|max>)", "[level]", "Set reasoning effort (default|none|minimal|low|medium|high|extra|max)"),
    BuiltinCommand("/resume", "Open saved session picker (or /resume <id>)", "[id]", "Open session picker or resume a saved session by ID/prefix"),
    BuiltinCommand("/fork", "Branch current conversation into a new session (/fork [title])", "[title]", "Branch current conversation into a new persisted session"),
    BuiltinCommand("/tree", "Browse user turns and fork from any earlier turn", help_desc="Browse turns and fork from any earlier point"),
    BuiltinCommand("/compact", "Manually compact conversation history (/compact [focus])", "[focus]", "Manually compact conversation history on idle thread"),
    BuiltinCommand("/export", "Export transcript as self-contained HTML or JSONL (/export [file])", "[file]", "Export transcript as self-contained HTML or JSONL"),
    BuiltinCommand("/sessions", "List or search saved sessions (/sessions [--all] [query])", "[--all] [query]", "List/search saved sessions for this workspace"),
    BuiltinCommand("/clear", "Clear transcript and start a fresh session", help_desc="Cancel active run, clear transcript, start fresh session"),
    BuiltinCommand("/mode", "Show permission mode (/mode [mode])", "[full|auto|read-only]", "Change permission mode (local or remote ara serve)"),
    BuiltinCommand("/mode auto", "Permission mode: ask only on risky commands", in_help=False),
    BuiltinCommand("/mode full", "Permission mode: run all tools without asking", in_help=False),
    BuiltinCommand("/mode read-only", "Permission mode: ask before every write or shell command", in_help=False),
    BuiltinCommand("/theme", "List or switch TUI themes", "[name]", "List available themes or switch active TUI theme"),
    BuiltinCommand("/tools", "Toggle expanded/collapsed tool output (Ctrl+O)", help_desc="Toggle expanded/collapsed tool blocks (Ctrl+O)"),
    BuiltinCommand("/thinking", "Toggle expanded/collapsed thinking blocks (Ctrl+T)", help_desc="Toggle expanded/collapsed thinking blocks (Ctrl+T)"),
    BuiltinCommand("/plugins", "List core plugins, prompts, and TUI customizations", help_desc="List core plugins, prompt templates & TUI customizations"),
    BuiltinCommand("/reload", "Hot-reload core plugins and TUI customizations", help_desc="Hot-reload core plugins (.ara/plugins/) & TUI customizations (.ara/tui/)"),
    BuiltinCommand("/trace", "Show last turn trace ID and OTel viewer URL"),
    BuiltinCommand("/logs", "Show recent unified JSONL log entries", "[n]", "Show recent correlated JSONL logs (default 15)"),
    BuiltinCommand("/copy", "Copy last assistant response to clipboard"),
    BuiltinCommand("/quit", "Exit Ara TUI"),
)

_KEYS_AND_SHELL_HELP = """\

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


def render_slash_help(extra_cmds: list[object] = ()) -> str:  # type: ignore[assignment]
    lines = ["Commands:"]
    for spec in BUILTIN_COMMANDS:
        if spec.in_help:
            lines.append(f"  {spec.help_label:<28} {spec.resolved_help_desc}")
    help_text = "\n".join(lines) + _KEYS_AND_SHELL_HELP
    builtin_names = {c.name.split()[0] for c in BUILTIN_COMMANDS}
    extras = [c for c in extra_cmds if getattr(c, "name", "") not in builtin_names]
    if extras:
        extra_lines = ["", "Extensions & Core Commands:"]
        for spec in extras:
            extra_lines.append(f"  {getattr(spec, 'name', ''):<28} {getattr(spec, 'description', '')}")
        help_text = help_text + "\n" + "\n".join(extra_lines)
    return help_text


def all_slash_suggestions(app: AraTuiApp) -> list[SuggestionItem]:
    seen: set[str] = set()
    items: list[SuggestionItem] = []
    for cmd in BUILTIN_COMMANDS:
        key = cmd.name.lower()
        if key not in seen:
            seen.add(key)
            items.append(
                SuggestionItem(value=cmd.name, label=cmd.name, description=cmd.description, kind="command")
            )
    for spec in app.core_commands():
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


class AraSlashCommandsProvider(Provider):
    """Command palette provider merging built-in TUI commands and `ara-core` plugin commands."""

    def _all_commands(self, app: AraTuiApp) -> list[tuple[str, str]]:
        combined = [(c.name, c.description) for c in BUILTIN_COMMANDS]
        for spec in app.core_commands():
            combined.append((spec.name, spec.description))
        return combined

    async def discover(self) -> Hits:
        app = cast("AraTuiApp", self.app)
        for cmd, desc in self._all_commands(app):
            yield DiscoveryHit(cmd, partial(app.execute_slash_command, cmd), help=escape(desc))

    async def search(self, query: str) -> Hits:
        app = cast("AraTuiApp", self.app)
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


class WorkspaceFileProvider(Provider):
    """Command palette provider to insert `@path` file references from the workspace."""

    async def search(self, query: str) -> Hits:
        app = cast("AraTuiApp", self.app)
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


async def execute_slash_command(app: AraTuiApp, raw: str) -> None:
    try:
        await _dispatch_slash_command(app, raw)
    except (HTTPError, OSError) as exc:
        await app._apply_actions(app.state.add_notice(str(exc), level="error"))


async def _dispatch_slash_command(app: AraTuiApp, raw: str) -> None:
    parts = raw.strip().split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("/quit", "/exit", "/q"):
        app.exit()
        return

    if cmd == "/help":
        await app._dismiss_welcome()
        await app._apply_actions(app.state.add_notice(render_slash_help(app.core_commands())))
        return

    if cmd == "/clear":
        await app._turns.cancel_inline_shell()
        app._turns.queued_prompts.clear()
        app.query_one(Composer).set_queue_count(0)
        await app._cancel_active_run()
        app.transport.reset()
        app.state.active_thread_id = app.transport.thread_id
        app._reset_usage()
        await app._apply_actions(app.state.clear(keep_pending=False, reset_canvas=True))
        await app._resubscribe_events()
        await app._apply_actions(app.state.add_notice("Conversation cleared"))
        return

    if cmd == "/tools":
        app.action_toggle_tools()
        label = "expanded" if app._tools_expanded else "collapsed"
        await app._apply_actions(app.state.add_notice(f"Tool output: {label}"))
        return

    if cmd == "/thinking":
        app.action_toggle_thinking()
        label = "expanded" if app._thinking_expanded else "collapsed"
        await app._apply_actions(app.state.add_notice(f"Thinking blocks: {label}"))
        return

    if cmd == "/canvas" and not arg:
        await app.action_toggle_canvas()
        return

    if cmd == "/canvas" and arg:
        arg_parts = arg.strip().split()
        if (
            len(arg_parts) == 2
            and arg_parts[0].lower() == "page"
            and arg_parts[1].lower()
            not in ("new", "add", "create", "rename", "rm", "remove", "delete")
        ):
            if app.state.select_canvas_page(arg_parts[1]):
                app._canvas.set_canvas_open(True)
                await app._canvas.refresh_canvas_pane()
                return

    if cmd == "/theme":
        await _cmd_theme(app, arg)
        return

    if cmd == "/reload":
        await _cmd_reload(app)
        return

    if cmd == "/trace":
        await _cmd_trace(app)
        return

    if cmd == "/logs":
        await _cmd_logs(app, arg)
        return

    if cmd == "/copy":
        last = app.state.last_assistant_text
        if not last:
            await app._apply_actions(
                app.state.add_notice("No assistant response to copy yet", level="warning")
            )
        else:
            app.copy_to_clipboard(last)
            await app._apply_actions(
                app.state.add_notice(f"Copied last response ({len(last):,} chars)")
            )
        return

    if cmd == "/model":
        if not arg:
            await app._pickers.open_model_picker()
        else:
            await app._pickers.switch_model(arg)
        return

    if cmd == "/effort":
        if not arg:
            await app._pickers.open_effort_picker()
        else:
            await app._pickers.set_reasoning_effort(arg)
        return

    if cmd == "/resume":
        if not arg:
            await app._pickers.open_resume_picker(all_workspaces=False)
        else:
            await app._pickers.perform_resume(arg)
        return

    if cmd == "/fork":
        await _cmd_fork(app, arg)
        return

    if cmd == "/tree":
        await app._pickers.open_tree_picker()
        return

    if cmd == "/compact":
        await _cmd_compact(app, arg)
        return

    if cmd == "/export":
        await _cmd_export(app, arg)
        return

    if cmd == "/sessions":
        await _cmd_sessions(app, arg)
        return

    if cmd == "/mode":
        await _cmd_mode(app, arg)
        return

    # Delegate unknown slash commands (including core `/plugins`, `/perf`, `/trust`) to `ara-core`.
    core_cmd_names = {c.name.lower() for c in app.core_commands()}
    if cmd in core_cmd_names:
        app._spawn_extension_stream(lambda: app.transport.execute_command(raw), label=f"Command {cmd}")
        if cmd == "/plugins":
            await _maybe_show_tui_customization_summary(app)
        return

    await app._apply_actions(
        app.state.add_notice(f"Unknown command: {cmd} (try /help)", level="warning")
    )


async def _cmd_theme(app: AraTuiApp, arg: str) -> None:
    await app._dismiss_welcome()
    if not arg:
        names = ", ".join(sorted(app.available_themes))
        await app._apply_actions(
            app.state.add_notice(f"Active theme: {app.theme}\n  Available: {names}")
        )
        return
    resolved = app._resolve_theme_name(arg)
    if resolved is None:
        await app._apply_actions(app.state.add_notice(f"Unknown theme: {arg}", level="error"))
        return
    app.theme = resolved
    await app._apply_actions(app.state.add_notice(f"Switched theme to {resolved}"))


async def _cmd_reload(app: AraTuiApp) -> None:
    await app._dismiss_welcome()
    app._pickers.invalidate_caches()
    parts_msg: list[str] = []
    try:
        res = await app.transport.reload_plugins()
        if res.loaded:
            parts_msg.append(f"plugins: {', '.join(res.loaded)}")
        if res.prompts:
            parts_msg.append(f"prompts: {', '.join(res.prompts)}")
        for err in res.errors:
            await app._apply_actions(
                app.state.add_notice(f"Plugin error ({err.source}): {err.error}", level="error")
            )
    except NotImplementedError:
        pass
    except Exception as exc:
        await app._apply_actions(app.state.add_notice(f"Plugin reload failed: {exc}", level="error"))

    custom_res = app.customizations.reload()
    app.customizations.apply_to_app(app)
    if custom_res.components:
        parts_msg.append(f"tui a2ui: {', '.join(custom_res.components)}")
    if custom_res.themes:
        parts_msg.append(f"tui themes: {', '.join(custom_res.themes)}")
    if custom_res.styles:
        parts_msg.append(f"tui css: {len(custom_res.styles)}")
    if custom_res.keybindings:
        parts_msg.append(f"tui keys: {custom_res.keybindings}")
    for err in app.customizations.errors:
        await app._apply_actions(
            app.state.add_notice(
                f"TUI customization error ({err.source}): {err.error}", level="error"
            )
        )

    app._sync_status_chips_from_transport()
    summary = "Reloaded " + " · ".join(parts_msg) if parts_msg else "Reloaded (nothing found)"
    await app._apply_actions(app.state.add_notice(summary))


async def _cmd_trace(app: AraTuiApp) -> None:
    await app._dismiss_welcome()
    st = telemetry_status()
    lines = [
        f"OTel: {'active' if st['otel_active'] else 'disabled'} "
        f"(service={st['service_name']}, project={st['project_name']})"
    ]
    if app._turns.last_trace_id:
        lines.append(f"Last trace_id: {app._turns.last_trace_id}")
    else:
        lines.append("Last trace_id: (no traced turn yet)")
    if st.get("viewer_url"):
        lines.append(f"Viewer: {st['viewer_url']}")
    if st.get("log_file"):
        lines.append(f"Log file: {st['log_file']}")
    await app._apply_actions(app.state.add_notice("\n  ".join(lines)))


async def _cmd_logs(app: AraTuiApp, arg: str) -> None:
    await app._dismiss_welcome()
    limit = max(1, min(int(arg), 100)) if arg.isdigit() else 15
    entries = read_recent_logs(limit=limit)
    if not entries:
        await app._apply_actions(app.state.add_notice("No log entries recorded yet"))
        return
    lines = [
        f"{e.ts.astimezone().strftime('%H:%M:%S')} {e.level:<5} {e.layer:<6}"
        f"{f' [{e.trace_id[:8]}]' if e.trace_id else ''} {e.msg}"
        for e in entries
    ]
    await app._apply_actions(
        app.state.add_notice(f"Recent logs ({len(entries)}):\n  " + "\n  ".join(lines))
    )


async def _cmd_fork(app: AraTuiApp, arg: str) -> None:
    await app._dismiss_welcome()
    try:
        summary, _snapshot = await app.transport.fork_session(title=arg or None)
    except NotImplementedError:
        await app._apply_actions(
            app.state.add_notice("Session forking is not supported on this transport", level="warning")
        )
        return
    except Exception as exc:
        await app._apply_actions(app.state.add_notice(f"Could not fork session: {exc}", level="error"))
        return
    app.state.active_thread_id = app.transport.thread_id
    await app._apply_actions(app.state.hydrate_surfaces(None))
    await app._resubscribe_events()
    try:
        proj = await app.transport.get_surfaces()
        await app._apply_actions(app.state.hydrate_surfaces(proj))
    except Exception:
        pass
    await app._apply_actions(
        app.state.add_notice(
            f"Forked into new session {summary.session_id[:8]} "
            f"({summary.message_count} msgs · {summary.title or 'untitled'})"
        )
    )


async def _cmd_compact(app: AraTuiApp, arg: str) -> None:
    await app._dismiss_welcome()
    if app._is_busy:
        await app._apply_actions(
            app.state.add_notice("Cannot compact while a turn is running", level="warning")
        )
        return
    await app._apply_actions(app.state.add_notice("Compacting conversation history…"))
    try:
        result, snapshot = await app.transport.compact(focus=arg or None)
    except NotImplementedError:
        await app._apply_actions(
            app.state.add_notice("Compaction is not supported on this transport", level="warning")
        )
        return
    except Exception as exc:
        await app._apply_actions(app.state.add_notice(f"Compaction failed: {exc}", level="error"))
        return
    app._reset_usage()
    actions = app.state.apply(snapshot)
    await app._apply_actions(actions)
    projection = app.state.cached_surface_projection()
    authoritative = False
    try:
        latest = await app.transport.get_surfaces()
        if isinstance(latest, dict) and latest.get("canvasRev", -1) >= app.state.canvas_rev:
            projection = latest
            authoritative = True
    except Exception:
        pass
    await app._apply_actions(app.state.hydrate_surfaces(projection, authoritative=authoritative))
    msg = (
        f"Compacted {result.before_messages} → {result.after_messages} msgs "
        f"(~{result.before_tokens:,} → ~{result.after_tokens:,} tokens)"
        if result.compacted
        else "History is already compact"
    )
    await app._apply_actions(app.state.add_notice(msg))


async def _cmd_export(app: AraTuiApp, arg: str) -> None:
    await app._dismiss_welcome()
    fmt = "jsonl" if arg.lower().endswith(".jsonl") or arg.lower() == "jsonl" else "html"
    try:
        content, _mime, default_name = await app.transport.export_transcript(fmt=fmt)
    except NotImplementedError:
        await app._apply_actions(
            app.state.add_notice("Export is not supported on this transport", level="warning")
        )
        return
    except Exception as exc:
        await app._apply_actions(app.state.add_notice(f"Export failed: {exc}", level="error"))
        return
    target = (
        Path(arg).expanduser()
        if arg and arg.lower() not in ("html", "jsonl")
        else (app.workspace_dir / default_name)
    )
    if not target.is_absolute():
        target = (app.workspace_dir / target).resolve()
    try:
        target.write_text(content, encoding="utf-8")
    except OSError as exc:
        await app._apply_actions(app.state.add_notice(f"Export failed: {exc}", level="error"))
        return
    await app._apply_actions(app.state.add_notice(f"Exported transcript ({fmt.upper()}) to {target}"))


async def _cmd_sessions(app: AraTuiApp, arg: str) -> None:
    await app._dismiss_welcome()
    tokens = arg.split()
    all_ws = "--all" in tokens
    query_text = " ".join(t for t in tokens if t != "--all").strip() or None
    sessions = await app.transport.list_sessions(all_workspaces=all_ws, query=query_text, limit=15)
    if not sessions:
        await app._apply_actions(app.state.add_notice("No saved sessions found"))
        return
    lines = [
        f"{s.session_id[:8]}  {s.updated_at.astimezone().strftime('%m-%d %H:%M')}  "
        f"{s.model}  ({s.message_count} msgs)  {s.title or '(untitled)'}"
        for s in sessions
    ]
    await app._apply_actions(
        app.state.add_notice("Saved sessions (use /resume to load):\n  " + "\n  ".join(lines))
    )


async def _cmd_mode(app: AraTuiApp, arg: str) -> None:
    if not arg:
        await app._apply_actions(
            app.state.add_notice(f"Permission mode: {app.transport.permission_mode}")
        )
        return
    if arg not in VALID_PERMISSION_MODES:
        await app._apply_actions(
            app.state.add_notice("Expected /mode full | auto | read-only", level="error")
        )
        return
    mode = cast("PermissionMode", arg)
    try:
        mode = await app.transport.switch_permission_mode(mode)
    except NotImplementedError:
        await app._apply_actions(
            app.state.add_notice("Permission mode is not supported by this transport", level="warning")
        )
        return
    except Exception as exc:
        await app._apply_actions(
            app.state.add_notice(f"Could not update permission mode: {exc}", level="error")
        )
        return
    app._permission_mode = mode
    app.query_one(StatusFooter).permission_mode = mode
    app._sync_composer_mode()
    await app._apply_actions(app.state.add_notice(f"Permission mode set to {mode}"))


async def _maybe_show_tui_customization_summary(app: AraTuiApp) -> None:
    cust = app.customizations
    if not (cust.a2ui_components or cust.themes or cust.css_blocks or cust.keybindings):
        return
    bits: list[str] = []
    if cust.a2ui_components:
        bits.append("a2ui:" + ",".join(sorted(cust.a2ui_components)))
    if cust.themes:
        bits.append("themes:" + ",".join(sorted(cust.themes)))
    if cust.css_blocks:
        bits.append(f"css:{len(cust.css_blocks)}")
    if cust.keybindings:
        bits.append(f"keys:{len(cust.keybindings)}")
    await app._apply_actions(app.state.add_notice(f"[tui customizations] {', '.join(bits)}"))
