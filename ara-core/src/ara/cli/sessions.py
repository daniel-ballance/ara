"""`ara sessions` CLI subcommands (list, show, fork, delete)."""

from pathlib import Path
from typing import Annotated

import typer
from rich.markup import escape
from rich.table import Table

from ara.cli.app import app, console

sessions_app = typer.Typer(
    help="List, inspect, fork, or delete persisted Ara sessions.",
    no_args_is_help=False,
)
app.add_typer(sessions_app, name="sessions")


@sessions_app.callback(invoke_without_command=True)
def list_saved_sessions(
    ctx: typer.Context,
    all_workspaces: Annotated[
        bool,
        typer.Option("--all", help="Show sessions across all workspaces, not just cwd."),
    ] = False,
    query: Annotated[
        str | None,
        typer.Option("--query", "-q", help="Filter sessions by ID, title, model, or agent."),
    ] = None,
    limit: Annotated[
        int,
        typer.Option("--limit", "-n", help="Maximum number of sessions to show."),
    ] = 20,
) -> None:
    """List persisted Ara sessions (use `ara -c` or `ara --resume <id>` to continue)."""
    if ctx.invoked_subcommand is not None:
        return

    from rich.text import Text

    from ara.core.sessions import SessionStore

    store = SessionStore()
    sessions = store.list(
        workspace_dir=None if all_workspaces else Path.cwd().resolve(),
        query=query,
        limit=limit,
    )
    if not sessions:
        scope = "any workspace" if all_workspaces else str(Path.cwd().resolve())
        console.print(f"[dim]No saved sessions found for {scope}.[/dim]")
        return

    table = Table(title="Saved Ara Sessions")
    table.add_column("ID", style="bold cyan", no_wrap=True)
    table.add_column("Updated", style="dim", no_wrap=True)
    table.add_column("Model", style="magenta")
    table.add_column("Msgs", justify="right")
    table.add_column("Title")
    if all_workspaces:
        table.add_column("Workspace", style="dim")

    for s in sessions:
        row: list[str | Text] = [
            s.session_id[:8],
            s.updated_at.astimezone().strftime("%Y-%m-%d %H:%M"),
            Text(s.model),
            str(s.message_count),
            Text(s.title or "(untitled)"),
        ]
        if all_workspaces:
            row.append(Text(Path(s.workspace_dir).name or s.workspace_dir))
        table.add_row(*row)

    console.print(table)


@sessions_app.command("show")
def show_saved_session(
    session_id: Annotated[str, typer.Argument(help="Session ID or unambiguous prefix.")],
    limit: Annotated[
        int,
        typer.Option("--limit", "-n", help="Maximum number of messages to display."),
    ] = 20,
) -> None:
    """Inspect a saved session's metadata and message transcript preview."""
    from rich.text import Text

    from ara.core.attachments import extract_text_from_content
    from ara.core.sessions import SessionStore, messages_to_agui_snapshot

    store = SessionStore()
    try:
        summary, messages = store.load(session_id)
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[bold red]{escape(str(exc))}[/bold red]")
        raise typer.Exit(code=1) from None

    console.print(
        f"[bold cyan]{escape(summary.session_id)}[/bold cyan]  "
        f"[magenta]{escape(summary.model)}[/magenta]  "
        f"[dim]{escape(summary.agent_name)} · {summary.message_count} msgs · {escape(summary.workspace_dir)}[/dim]"
    )
    if summary.title:
        console.print(Text(f"Title: {summary.title}", style="bold"))

    snapshot = messages_to_agui_snapshot(messages)
    shown = snapshot.messages[-limit:] if limit > 0 else snapshot.messages
    if not shown:
        console.print("[dim](no displayable messages)[/dim]")
        return

    for msg in shown:
        role = getattr(msg, "role", "unknown")
        content = getattr(msg, "content", None)
        tool_calls = getattr(msg, "tool_calls", None) or []
        role_style = {"user": "bold cyan", "assistant": "bold green", "tool": "dim"}.get(
            role, "dim"
        )
        text = extract_text_from_content(content, include_attachment_fallback=True)
        preview = " ".join(text.split())[:220]
        if not preview and tool_calls:
            names = ", ".join(tc.function.name for tc in tool_calls)
            preview = f"[tool calls: {names}]"
        line = Text()
        line.append(f"{role:<9} ", style=role_style)
        line.append(preview or "(empty)")
        console.print(line)


@sessions_app.command("fork")
def fork_saved_session(
    session_id: Annotated[str, typer.Argument(help="Source session ID or unambiguous prefix.")],
    title: Annotated[
        str | None,
        typer.Option("--title", "-t", help="Optional title for the forked session."),
    ] = None,
) -> None:
    """Branch a saved session into a brand-new session ID."""
    from ara.core.sessions import SessionStore

    store = SessionStore()
    try:
        summary, _messages = store.fork(session_id, title=title)
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[bold red]{escape(str(exc))}[/bold red]")
        raise typer.Exit(code=1) from None

    console.print(
        f"[bold green]Forked[/bold green] into [cyan]{escape(summary.session_id[:8])}[/cyan] "
        f"({summary.message_count} msgs · {escape(summary.title or 'untitled')})"
    )


@sessions_app.command("delete")
def delete_saved_session(
    session_id: Annotated[str, typer.Argument(help="Session ID or unambiguous prefix to delete.")],
) -> None:
    """Delete a saved session by ID or prefix."""
    from ara.core.sessions import SessionStore

    store = SessionStore()
    from ara.core.step_retention import idle_session, purge_steps
    from ara.state_paths import resolve_project_state_layout

    try:
        sid = store.resolve_session_id(session_id)
        with idle_session(store, sid):
            meta = store.load_meta(sid, exact=True)
            if meta.thread_workspace_dir:
                from ara.core.context_store import chat_location

                layout = chat_location(sid).layout
            else:
                layout = resolve_project_state_layout(Path(meta.workspace_dir))
            purge_steps(layout.steps_db, sid)
            deleted = store.delete(sid, exact=True)
    except FileNotFoundError:
        deleted = False
    except ValueError as exc:
        console.print(f"[bold red]{escape(str(exc))}[/bold red]")
        raise typer.Exit(code=1) from None
    if not deleted:
        console.print(
            f"[bold red]Session not found (or ambiguous prefix):[/bold red] {escape(session_id)}"
        )
        raise typer.Exit(code=1)
    console.print(f"[green]Deleted session {escape(session_id)}[/green]")
