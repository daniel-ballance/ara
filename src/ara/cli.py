"""Typer + Rich CLI for Ara (`ara-core` + Textual AG-UI TUI).

Examples:
    uv run ara                                  # launch Ara's Textual AG-UI TUI
    uv run ara -c                               # continue the most recent session in this workspace
    uv run ara --resume <id>                    # resume a specific saved session (prefix OK)
    uv run ara -a py -m chatgpt:gpt-6.2-sol     # pick agent & model
    uv run ara run "Explain this repo"          # headless non-interactive run (UI-free stdout)
    uv run ara run "Summarize" --json           # stream raw AG-UI 1.0 NDJSON events to stdout
    uv run ara serve --port 8000                # serve ara-core over AG-UI 1.0 HTTP SSE
    uv run ara sessions                         # list persisted sessions
    uv run ara list                             # list available YAML agent specs
    uv run ara providers [--models]             # show subscription providers & auth status
    uv run ara login chatgpt                    # sign in to a subscription provider
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

# PEP 810 (Python 3.15): keep `uv run ara --help`, `list`, `sessions`, and `providers`
# instant by deferring heavy PyYAML / Textual / Pydantic AI imports until needed.
lazy import yaml

AGENTS_DIR = Path(__file__).parent / "agents"

console = Console()

app = typer.Typer(
    help="Launch Ara's Textual AG-UI TUI, run headlessly, serve ara-core over AG-UI 1.0, or manage providers.",
    no_args_is_help=False,
)


def _start_tui(
    *,
    agent: str | None,
    model: str | None,
    url: str | None,
    permission_mode: str | None,
    prompt: str | None,
    continue_session: bool,
    resume: str | None,
) -> None:
    from ara.tui.app import launch_tui

    try:
        launch_tui(
            agent_name=agent,
            model_override=model,
            url=url,
            permission_mode=permission_mode,
            initial_prompt=prompt,
            continue_session=continue_session,
            resume_session=resume,
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[bold red]{exc}[/bold red]")
        raise typer.Exit(code=1) from None


@app.callback(invoke_without_command=True)
def launch(
    ctx: typer.Context,
    agent: Annotated[
        str | None,
        typer.Option(
            "-a",
            "--agent",
            help="Agent YAML name in src/ara/agents/ (defaults to ARA_AGENT / 'ara').",
        ),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option(
            "-m",
            "--model",
            help="Override model as `<provider:model>` (e.g. 'chatgpt:gpt-6.2-sol', 'x:grok-4.7', 'anthropic:claude-sonnet-4-6').",
        ),
    ] = None,
    url: Annotated[
        str | None,
        typer.Option(
            "--url",
            help="Connect to an external AG-UI 1.0 HTTP SSE endpoint instead of running in-process.",
        ),
    ] = None,
    permission_mode: Annotated[
        str | None,
        typer.Option(
            "--permission-mode",
            help="Local tool permission mode: 'full', 'auto' (default), or 'read-only'.",
        ),
    ] = None,
    prompt: Annotated[
        str | None,
        typer.Option(
            "-p",
            "--prompt",
            help="Optional initial prompt submitted immediately when the TUI opens.",
        ),
    ] = None,
    continue_session: Annotated[
        bool,
        typer.Option(
            "-c",
            "--continue",
            help="Resume the most recent persisted session for this workspace.",
        ),
    ] = False,
    resume: Annotated[
        str | None,
        typer.Option(
            "--resume",
            help="Resume a persisted session by ID (or prefix).",
        ),
    ] = None,
) -> None:
    """Launch Ara's Pi-inspired Textual TUI powered by `ara-core` and AG-UI 1.0."""
    if ctx.invoked_subcommand is not None:
        return

    _start_tui(
        agent=agent,
        model=model,
        url=url,
        permission_mode=permission_mode,
        prompt=prompt,
        continue_session=continue_session,
        resume=resume,
    )


@app.command("tui")
def run_tui(
    agent: Annotated[
        str | None,
        typer.Option(
            "-a",
            "--agent",
            help="Agent YAML name in src/ara/agents/ (defaults to ARA_AGENT / 'ara').",
        ),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option(
            "-m",
            "--model",
            help="Override model as `<provider:model>` (e.g. 'chatgpt:gpt-6.2-sol', 'x:grok-4.7', 'anthropic:claude-sonnet-4-6').",
        ),
    ] = None,
    url: Annotated[
        str | None,
        typer.Option(
            "--url",
            help="Connect to an external AG-UI 1.0 HTTP SSE endpoint instead of running in-process.",
        ),
    ] = None,
    permission_mode: Annotated[
        str | None,
        typer.Option(
            "--permission-mode",
            help="Local tool permission mode: 'full', 'auto' (default), or 'read-only'.",
        ),
    ] = None,
    prompt: Annotated[
        str | None,
        typer.Option(
            "-p",
            "--prompt",
            help="Optional initial prompt submitted immediately when the TUI opens.",
        ),
    ] = None,
    continue_session: Annotated[
        bool,
        typer.Option(
            "-c",
            "--continue",
            help="Resume the most recent persisted session for this workspace.",
        ),
    ] = False,
    resume: Annotated[
        str | None,
        typer.Option(
            "--resume",
            help="Resume a persisted session by ID (or prefix).",
        ),
    ] = None,
) -> None:
    """Alias for launching Ara's Textual AG-UI TUI."""
    _start_tui(
        agent=agent,
        model=model,
        url=url,
        permission_mode=permission_mode,
        prompt=prompt,
        continue_session=continue_session,
        resume=resume,
    )


@app.command("run")
def run_prompt(
    prompt: Annotated[
        str | None,
        typer.Argument(
            help="Prompt to execute headlessly (reads from stdin when omitted or '-').",
        ),
    ] = None,
    agent: Annotated[
        str | None,
        typer.Option(
            "-a",
            "--agent",
            help="Agent YAML name in src/ara/agents/ (defaults to ARA_AGENT / 'ara').",
        ),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option(
            "-m",
            "--model",
            help="Override model as `<provider:model>`.",
        ),
    ] = None,
    permission_mode: Annotated[
        str | None,
        typer.Option(
            "--permission-mode",
            help="Tool permission mode: 'full', 'auto' (default), or 'read-only'.",
        ),
    ] = None,
    continue_session: Annotated[
        bool,
        typer.Option(
            "-c",
            "--continue",
            help="Continue the most recent persisted session for this workspace.",
        ),
    ] = False,
    resume: Annotated[
        str | None,
        typer.Option(
            "--resume",
            help="Resume a persisted session by ID (or prefix).",
        ),
    ] = None,
    json_events: Annotated[
        bool,
        typer.Option(
            "--json",
            help="Emit raw AG-UI 1.0 events as NDJSON to stdout instead of plain text.",
        ),
    ] = False,
) -> None:
    """Run one prompt headlessly via `ara-core` (no TUI; pipe-friendly stdout)."""
    err_console = Console(stderr=True)
    resolved_prompt = prompt
    if resolved_prompt is None or resolved_prompt == "-":
        if not sys.stdin.isatty():
            resolved_prompt = sys.stdin.read().strip()
        else:
            resolved_prompt = ""
    if not resolved_prompt:
        err_console.print("[bold red]Provide a prompt argument or pipe text via stdin.[/bold red]")
        raise typer.Exit(code=1)

    from ara.core.headless import run_headless

    try:
        code = asyncio.run(
            run_headless(
                resolved_prompt,
                agent_name=agent,
                model_override=model,
                permission_mode=permission_mode,
                continue_session=continue_session,
                resume_session=resume,
                json_events=json_events,
            )
        )
    except (FileNotFoundError, ValueError) as exc:
        err_console.print(f"[bold red]{exc}[/bold red]")
        raise typer.Exit(code=1) from None

    if code != 0:
        raise typer.Exit(code=code)


@app.command("serve")
def serve_core(
    agent: Annotated[
        str | None,
        typer.Option(
            "-a",
            "--agent",
            help="Agent YAML name in src/ara/agents/ (defaults to ARA_AGENT / 'ara').",
        ),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option(
            "-m",
            "--model",
            help="Override model as `<provider:model>` (e.g. 'chatgpt:gpt-6.2-sol', 'x:grok-4.7', 'anthropic:claude-sonnet-4-6').",
        ),
    ] = None,
    host: Annotated[
        str,
        typer.Option("--host", help="Bind host for the AG-UI 1.0 HTTP server."),
    ] = "127.0.0.1",
    port: Annotated[
        int,
        typer.Option("--port", help="Bind port for the AG-UI 1.0 HTTP server."),
    ] = 8000,
    permission_mode: Annotated[
        str | None,
        typer.Option(
            "--permission-mode",
            help="Tool permission mode: 'full', 'auto' (default), or 'read-only'.",
        ),
    ] = None,
) -> None:
    """Serve `ara-core` over AG-UI 1.0 HTTP SSE (for `ara --url` or any AG-UI frontend)."""
    from ara.core.server import serve_agui
    from ara.settings import get_settings

    resolved_agent = agent or get_settings().agent
    console.print(
        f"[bold cyan]Serving ara-core ({resolved_agent})[/bold cyan] at "
        f"[green]http://{host}:{port}/ag-ui[/green]"
    )
    try:
        serve_agui(
            agent_name=resolved_agent,
            model_override=model,
            host=host,
            port=port,
            permission_mode=permission_mode,
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[bold red]{exc}[/bold red]")
        raise typer.Exit(code=1) from None


@app.command("sessions")
def list_saved_sessions(
    all_workspaces: Annotated[
        bool,
        typer.Option("--all", help="Show sessions across all workspaces, not just cwd."),
    ] = False,
    limit: Annotated[
        int,
        typer.Option("--limit", "-n", help="Maximum number of sessions to show."),
    ] = 20,
) -> None:
    """List persisted Ara sessions (use `ara -c` or `ara --resume <id>` to continue)."""
    from ara.core.sessions import SessionStore

    store = SessionStore()
    sessions = store.list(
        workspace_dir=None if all_workspaces else Path.cwd().resolve(),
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
        row = [
            s.session_id[:8],
            s.updated_at.astimezone().strftime("%Y-%m-%d %H:%M"),
            s.model,
            str(s.message_count),
            s.title or "(untitled)",
        ]
        if all_workspaces:
            row.append(Path(s.workspace_dir).name or s.workspace_dir)
        table.add_row(*row)

    console.print(table)


@app.command("logs")
def show_logs(
    limit: Annotated[
        int,
        typer.Option("--limit", "-n", help="Maximum number of log entries to show."),
    ] = 30,
    level: Annotated[
        str | None,
        typer.Option("--level", help="Filter by level (DEBUG, INFO, WARNING, ERROR)."),
    ] = None,
    trace: Annotated[
        str | None,
        typer.Option("--trace", help="Filter by OTel trace_id (exact or prefix)."),
    ] = None,
) -> None:
    """Inspect recent unified JSONL logs across `ara-core`, `ara-tui`, and CLI."""
    from ara.telemetry import read_recent_logs

    entries = read_recent_logs(limit=limit, level=level, trace_id=trace)
    if not entries:
        console.print("[dim]No matching log entries found.[/dim]")
        return

    table = Table(title="Ara Unified Logs")
    table.add_column("Time", style="dim", no_wrap=True)
    table.add_column("Level", no_wrap=True)
    table.add_column("Layer", style="cyan", no_wrap=True)
    table.add_column("Trace", style="magenta", no_wrap=True)
    table.add_column("Message")

    from rich.text import Text

    for e in entries:
        lvl_style = {
            "ERROR": "bold red",
            "WARNING": "yellow",
            "INFO": "green",
            "DEBUG": "dim",
        }.get(e.level, "")
        table.add_row(
            e.ts.astimezone().strftime("%H:%M:%S"),
            f"[{lvl_style}]{e.level}[/{lvl_style}]" if lvl_style else e.level,
            Text(f"{e.service}/{e.layer}"),
            e.trace_id[:8] if e.trace_id else "—",
            Text(e.msg),
        )

    console.print(table)


@app.command("list")
def list_agents() -> None:
    """List available agent YAML specs in src/ara/agents/."""
    table = Table(title="Available Ara Agents")
    table.add_column("Name", style="bold cyan")
    table.add_column("Description")
    table.add_column("Spec", style="dim")

    for yaml_file in sorted(AGENTS_DIR.glob("*.yaml")):
        data = yaml.safe_load(yaml_file.read_text(encoding="utf-8")) or {}
        description = str(data.get("description", "")).strip()
        try:
            display_path = str(yaml_file.relative_to(Path.cwd()))
        except ValueError:
            display_path = str(yaml_file)
        table.add_row(yaml_file.stem, description, display_path)

    console.print(table)


@app.command("providers")
def list_providers(
    models: Annotated[
        bool,
        typer.Option(
            "--models",
            help="Discover and print available models for all signed-in subscription providers.",
        ),
    ] = False,
) -> None:
    """Show Ara's custom subscription providers, extras, and sign-in status."""
    from ara.providers import (
        PROVIDERS,
        check_provider_status,
        discover_provider_models,
    )
    from ara.providers._storage import JsonCredentialStore

    store = JsonCredentialStore()
    table = Table(title="Ara Custom Providers")
    table.add_column("Prefix", style="bold cyan")
    table.add_column("Extra", style="magenta")
    table.add_column("Status")
    table.add_column("Description")

    signed_in: list[str] = []

    for spec in PROVIDERS.values():
        status = check_provider_status(spec.prefix, store=store)
        if status.signed_in:
            signed_in.append(spec.prefix)
        table.add_row(
            f"{spec.prefix}:",
            f"uv sync --extra {spec.extra}",
            status.rich_status,
            spec.summary,
        )

    console.print(table)

    if models:
        if not signed_in:
            console.print("[yellow]No signed-in providers to query.[/yellow]")
            return

        async def _discover_all() -> None:
            for prefix in signed_in:
                discovered = await discover_provider_models(prefix)
                console.print(f"\n[bold cyan]{prefix}:[/bold cyan] ({len(discovered)} models)")
                for name in discovered:
                    console.print(f"  {name}")

        asyncio.run(_discover_all())


@app.command("login")
def login(
    target: Annotated[
        str,
        typer.Argument(
            help="Provider to sign in to, e.g. 'chatgpt', 'x', 'x@work', 'claude', or 'google-ai'."
        ),
    ] = "chatgpt",
) -> None:
    """Sign in to an Ara subscription provider."""
    from ara.providers import PROVIDERS, login_provider

    provider, sep, profile = target.partition("@")
    resolved_profile = profile or None if sep else None

    if provider not in PROVIDERS:
        names = ", ".join(f"[cyan]{p}[/cyan]" for p in PROVIDERS)
        console.print(
            f"[bold red]Unsupported provider for `ara login`:[/bold red] {provider!r}\n"
            f"Supported subscription providers: {names}."
        )
        raise typer.Exit(code=1)

    try:
        message = asyncio.run(
            login_provider(provider, profile=resolved_profile, console=console)
        )
    except Exception as exc:
        console.print(f"[bold red]Login failed:[/bold red] {exc}")
        raise typer.Exit(code=1) from None

    console.print(f"[bold green]{message}[/bold green]")
