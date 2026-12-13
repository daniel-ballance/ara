"""Root Typer application and core commands for Ara CLI."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated, Literal

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

# PEP 810 (Python 3.15): keep `uv run ara --help`, `list`, `sessions`, and `providers`
# instant by deferring heavy asyncio / PyYAML / Textual / Pydantic AI imports until needed.
lazy import asyncio
lazy import yaml

AGENTS_DIR = Path(__file__).parent.parent / "agents"

console = Console()

app = typer.Typer(
    help="Launch Ara's Textual TUI, run headlessly, serve the Web UI & AG-UI 1.0 API, or manage sessions, providers, and extensions.",
    no_args_is_help=False,
)


def _start_tui(
    *,
    agent: str | None,
    model: str | None,
    url: str | None,
    token: str | None,
    permission_mode: str | None,
    prompt: str | None,
    continue_session: bool,
    resume: str | None,
    canvas: bool | None,
) -> None:
    try:
        from ara.tui.app import launch_tui
    except ImportError:
        console.print(
            "[bold red]The `ara-tui` package is not installed.[/bold red]\n"
            "Install it in this workspace with: [cyan]uv sync --all-packages[/cyan]"
        )
        raise typer.Exit(code=1) from None

    try:
        launch_tui(
            agent_name=agent,
            model_override=model,
            url=url,
            token=token,
            permission_mode=permission_mode,
            initial_prompt=prompt,
            continue_session=continue_session,
            resume_session=resume,
            layout=None if canvas is None else ("canvas-first" if canvas else "chat-first"),
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[bold red]{escape(str(exc))}[/bold red]")
        raise typer.Exit(code=1) from None


@app.callback(invoke_without_command=True)
def launch(
    ctx: typer.Context,
    agent: Annotated[
        str | None,
        typer.Option(
            "-a",
            "--agent",
            help="Agent YAML name (see `ara list`; defaults to ARA_AGENT / 'ara').",
        ),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option(
            "-m",
            "--model",
            help="Override model as `<provider:model>` (e.g. 'chatgpt:gpt-6.2-sol', 'claude:claude-sonnet-5-5', 'google-ai:gemini-4-neon', 'x:grok-4.7'; defaults to ARA_MODEL).",
        ),
    ] = None,
    url: Annotated[
        str | None,
        typer.Option(
            "--url",
            help="Connect to a remote AG-UI 1.0 HTTP SSE endpoint instead of running in-process (defaults to ARA_TUI_URL).",
        ),
    ] = None,
    token: Annotated[
        str | None,
        typer.Option(
            "--token",
            help="Bearer token for a protected `ara serve` endpoint (defaults to ARA_TUI_TOKEN / ARA_SERVER_TOKEN).",
        ),
    ] = None,
    permission_mode: Annotated[
        str | None,
        typer.Option(
            "--permission-mode",
            help="Tool permission mode: 'full', 'auto', or 'read-only' (defaults to ARA_TUI_PERMISSION_MODE / 'auto').",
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
    canvas: Annotated[
        bool | None, typer.Option("--canvas/--chat", help="Open the TUI in Canvas or Chat mode."),
    ] = None,
) -> None:
    """Launch Ara's Pi-inspired Textual TUI powered by `ara-core` and AG-UI 1.0."""
    if ctx.invoked_subcommand is not None:
        return

    _start_tui(
        agent=agent,
        model=model,
        url=url,
        token=token,
        permission_mode=permission_mode,
        prompt=prompt,
        continue_session=continue_session,
        resume=resume,
        canvas=canvas,
    )


@app.command("tui")
def run_tui(
    agent: Annotated[
        str | None,
        typer.Option(
            "-a",
            "--agent",
            help="Agent YAML name (see `ara list`; defaults to ARA_AGENT / 'ara').",
        ),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option(
            "-m",
            "--model",
            help="Override model as `<provider:model>` (e.g. 'chatgpt:gpt-6.2-sol', 'claude:claude-sonnet-5-5', 'google-ai:gemini-4-neon', 'x:grok-4.7'; defaults to ARA_MODEL).",
        ),
    ] = None,
    url: Annotated[
        str | None,
        typer.Option(
            "--url",
            help="Connect to a remote AG-UI 1.0 HTTP SSE endpoint instead of running in-process (defaults to ARA_TUI_URL).",
        ),
    ] = None,
    token: Annotated[
        str | None,
        typer.Option(
            "--token",
            help="Bearer token for a protected `ara serve` endpoint (defaults to ARA_TUI_TOKEN / ARA_SERVER_TOKEN).",
        ),
    ] = None,
    permission_mode: Annotated[
        str | None,
        typer.Option(
            "--permission-mode",
            help="Tool permission mode: 'full', 'auto', or 'read-only' (defaults to ARA_TUI_PERMISSION_MODE / 'auto').",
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
    canvas: Annotated[
        bool | None, typer.Option("--canvas/--chat", help="Open the TUI in Canvas or Chat mode."),
    ] = None,
) -> None:
    """Alias for launching Ara's Textual AG-UI TUI."""
    _start_tui(
        agent=agent,
        model=model,
        url=url,
        token=token,
        permission_mode=permission_mode,
        prompt=prompt,
        continue_session=continue_session,
        resume=resume,
        canvas=canvas,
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
            help="Agent YAML name (see `ara list`; defaults to ARA_AGENT / 'ara').",
        ),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option(
            "-m",
            "--model",
            help="Override model as `<provider:model>` (e.g. 'chatgpt:gpt-6.2-sol', 'claude:claude-sonnet-5-5'; defaults to ARA_MODEL).",
        ),
    ] = None,
    permission_mode: Annotated[
        str | None,
        typer.Option(
            "--permission-mode",
            help="Tool permission mode: 'full', 'auto', or 'read-only' (defaults to ARA_TUI_PERMISSION_MODE / 'auto').",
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
            help="Agent YAML name (see `ara list`; defaults to ARA_AGENT / 'ara').",
        ),
    ] = None,
    model: Annotated[
        str | None,
        typer.Option(
            "-m",
            "--model",
            help="Override model as `<provider:model>` (e.g. 'chatgpt:gpt-6.2-sol', 'claude:claude-sonnet-5-5', 'x:grok-4.7'; defaults to ARA_MODEL).",
        ),
    ] = None,
    host: Annotated[
        str | None,
        typer.Option("--host", help="Bind host for the HTTP server (defaults to ARA_SERVER_HOST / 127.0.0.1)."),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option("--port", help="Bind port for the HTTP server (defaults to ARA_SERVER_PORT / 8000)."),
    ] = None,
    permission_mode: Annotated[
        str | None,
        typer.Option(
            "--permission-mode",
            help="Tool permission mode: 'full', 'auto', or 'read-only' (defaults to ARA_TUI_PERMISSION_MODE / 'auto').",
        ),
    ] = None,
    token: Annotated[
        str | None,
        typer.Option(
            "--token",
            help="Optional Bearer token protecting all server endpoints (defaults to ARA_SERVER_TOKEN).",
        ),
    ] = None,
    cors_origin: Annotated[
        list[str] | None,
        typer.Option(
            "--cors-origin",
            help="Allowed browser CORS origin (repeatable; defaults to ARA_SERVER_CORS_ORIGINS).",
        ),
    ] = None,
    web: Annotated[
        bool,
        typer.Option(
            "--web/--no-web",
            help="Serve the built `ara-web` UI at `/` when present (uses ARA_SERVER_WEB_DIR or `ara-web/dist`).",
        ),
    ] = True,
    hub: Annotated[
        bool,
        typer.Option(
            "--hub/--no-hub",
            help="Enable multi-project Hub mode and Scratch workspace proxying.",
        ),
    ] = True,
    project_mode: Annotated[Literal["code", "chat"] | None, typer.Option(hidden=True)] = None,
    project_id: Annotated[str | None, typer.Option(hidden=True)] = None,
    chats_worker: Annotated[bool, typer.Option(hidden=True)] = False,
) -> None:
    """Serve the Ara Web UI (`/`) and AG-UI 1.0 HTTP SSE API (`/ag-ui`), with multi-project Hub support."""
    from ara.core.server import resolve_web_dir, serve_agui
    from ara.settings import get_settings

    settings = get_settings()
    resolved_agent = agent or settings.agent
    resolved_host = host or settings.server.host
    resolved_port = port if port is not None else settings.server.port
    has_auth = bool(token or settings.server.token)
    auth_note = " [dim](Bearer auth enabled)[/dim]" if has_auth else ""
    base_url = f"http://{resolved_host}:{resolved_port}"
    if web and resolve_web_dir(settings.server.web_dir) is not None:
        console.print(
            f"[bold cyan]Serving Ara Web UI ({resolved_agent})[/bold cyan] at "
            f"[green]{base_url}/[/green] [dim](AG-UI API: {base_url}/ag-ui)[/dim]{auth_note}"
        )
    else:
        console.print(
            f"[bold cyan]Serving ara-core ({resolved_agent})[/bold cyan] at "
            f"[green]{base_url}/ag-ui[/green]{auth_note}"
        )
    try:
        serve_agui(
            agent_name=resolved_agent,
            model_override=model,
            host=resolved_host,
            port=resolved_port,
            permission_mode=permission_mode,
            token=token,
            cors_origins=cors_origin,
            serve_web=web,
            enable_hub=hub,
            project_mode=project_mode,
            project_id=project_id,
            chats_worker=chats_worker,
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[bold red]{escape(str(exc))}[/bold red]")
        raise typer.Exit(code=1) from None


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
    from rich.text import Text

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
    """List available agent YAML specs (built-ins, trusted workspace, user, and packages)."""
    from ara.packages import discover_agent_specs

    table = Table(title="Available Ara Agents")
    table.add_column("Name", style="bold cyan")
    table.add_column("Source", style="magenta")
    table.add_column("Description")
    table.add_column("Spec", style="dim")

    for entry in discover_agent_specs(Path.cwd()).values():
        try:
            data = yaml.safe_load(entry.path.read_text(encoding="utf-8")) or {}
        except Exception:
            data = {}
        description = str(data.get("description", "")).strip()
        try:
            display_path = str(entry.path.relative_to(Path.cwd()))
        except ValueError:
            display_path = str(entry.path)
        table.add_row(entry.name, entry.source, description, display_path)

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
    device_code: Annotated[
        bool,
        typer.Option(
            "--device-code",
            help="Use device-code login for headless/SSH machines (`chatgpt`; default for `x`).",
        ),
    ] = False,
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
            login_provider(
                provider, profile=resolved_profile, console=console, device_code=device_code
            )
        )
    except Exception as exc:
        console.print(f"[bold red]Login failed:[/bold red] {exc}")
        raise typer.Exit(code=1) from None

    console.print(f"[bold green]{message}[/bold green]")


@app.command("trust")
def trust_cmd(
    path: Annotated[
        Path | None,
        typer.Argument(help="Workspace directory to trust or revoke (defaults to cwd)."),
    ] = None,
    revoke: Annotated[
        bool,
        typer.Option("--revoke", help="Revoke previously granted workspace trust."),
    ] = False,
) -> None:
    """Approve or revoke workspace trust for project-local plugins, MCP, agents, TUI, and Web code."""
    from ara.trust import (
        discover_untrusted_project_items,
        is_workspace_trusted,
        revoke_workspace_trust,
        trust_workspace,
    )

    target = (path or Path.cwd()).resolve()
    if revoke:
        removed = revoke_workspace_trust(target)
        if removed:
            console.print(f"[yellow]Revoked workspace trust for[/yellow] {target}")
        else:
            console.print(f"[dim]Workspace was not in trusted list:[/dim] {target}")
        return

    trust_workspace(target)
    console.print(f"[bold green]Trusted workspace:[/bold green] {target}")
    if is_workspace_trusted(target):
        remaining = discover_untrusted_project_items(target)
        if remaining:
            console.print(f"[dim]Note:[/dim] {', '.join(remaining)}")
