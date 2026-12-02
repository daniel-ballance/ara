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
from rich.markup import escape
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
    token: str | None,
    permission_mode: str | None,
    prompt: str | None,
    continue_session: bool,
    resume: str | None,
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
            help="Agent YAML name in ara-core/src/ara/agents/ (defaults to ARA_AGENT / 'ara').",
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
    token: Annotated[
        str | None,
        typer.Option(
            "--token",
            help="Bearer token for authenticating against a protected `ara serve` endpoint.",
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
        token=token,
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
            help="Agent YAML name in ara-core/src/ara/agents/ (defaults to ARA_AGENT / 'ara').",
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
    token: Annotated[
        str | None,
        typer.Option(
            "--token",
            help="Bearer token for authenticating against a protected `ara serve` endpoint.",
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
        token=token,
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
            help="Agent YAML name in ara-core/src/ara/agents/ (defaults to ARA_AGENT / 'ara').",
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
            help="Agent YAML name in ara-core/src/ara/agents/ (defaults to ARA_AGENT / 'ara').",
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
        str | None,
        typer.Option("--host", help="Bind host for the AG-UI 1.0 HTTP server (defaults to ARA_SERVER_HOST / 127.0.0.1)."),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option("--port", help="Bind port for the AG-UI 1.0 HTTP server (defaults to ARA_SERVER_PORT / 8000)."),
    ] = None,
    permission_mode: Annotated[
        str | None,
        typer.Option(
            "--permission-mode",
            help="Tool permission mode: 'full', 'auto' (default), or 'read-only'.",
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
            help="Serve the built ara-web UI at `/` when present (default: enabled).",
        ),
    ] = True,
    hub: Annotated[
        bool,
        typer.Option(
            "--hub/--no-hub",
            help="Enable multi-project Hub mode and Scratch workspace proxying (default: enabled).",
        ),
    ] = True,
) -> None:
    """Serve `ara-core` over AG-UI 1.0 HTTP SSE (for `ara --url` or any AG-UI frontend)."""
    from ara.core.server import serve_agui
    from ara.settings import get_settings

    settings = get_settings()
    resolved_agent = agent or settings.agent
    resolved_host = host or settings.server.host
    resolved_port = port if port is not None else settings.server.port
    has_auth = bool(token or settings.server.token)
    auth_note = " [dim](Bearer auth enabled)[/dim]" if has_auth else ""
    console.print(
        f"[bold cyan]Serving ara-core ({resolved_agent})[/bold cyan] at "
        f"[green]http://{resolved_host}:{resolved_port}/ag-ui[/green]{auth_note}"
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
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[bold red]{escape(str(exc))}[/bold red]")
        raise typer.Exit(code=1) from None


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

    from rich.text import Text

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
        content = getattr(msg, "content", None) or ""
        tool_calls = getattr(msg, "tool_calls", None) or []
        role_style = {"user": "bold cyan", "assistant": "bold green", "tool": "dim"}.get(
            role, "dim"
        )
        preview = " ".join(str(content).split())[:220]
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
    if not store.delete(session_id):
        console.print(
            f"[bold red]Session not found (or ambiguous prefix):[/bold red] {escape(session_id)}"
        )
        raise typer.Exit(code=1)
    console.print(f"[green]Deleted session {escape(session_id)}[/green]")


@app.command("eval")
def run_evals(
    agent: Annotated[
        list[str] | None,
        typer.Option(
            "-a",
            "--agent",
            help="Agent YAML name(s) to evaluate (repeatable; defaults to ARA_AGENT / 'ara').",
        ),
    ] = None,
    model: Annotated[
        list[str] | None,
        typer.Option(
            "-m",
            "--model",
            help="Model(s) to evaluate as `<provider:model>` (repeatable).",
        ),
    ] = None,
    cases: Annotated[
        Path | None,
        typer.Option("--cases", help="Optional YAML/JSON file with custom eval cases."),
    ] = None,
    case: Annotated[
        list[str] | None,
        typer.Option("--case", help="Filter to specific case ID(s) (repeatable)."),
    ] = None,
    dataset: Annotated[
        str,
        typer.Option("--dataset", help="Dataset name used in reports and Phoenix uploads."),
    ] = "ara-evals",
    phoenix: Annotated[
        bool,
        typer.Option(
            "--phoenix",
            help="Publish dataset, experiments, evaluations, and trace annotations to Arize Phoenix.",
        ),
    ] = False,
    phoenix_url: Annotated[
        str | None,
        typer.Option(
            "--phoenix-url",
            help="Explicit Arize Phoenix base URL (implies --phoenix; defaults to viewer URL / http://127.0.0.1:6006).",
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit full EvalRunReport JSON to stdout."),
    ] = False,
) -> None:
    """Run coding-agent benchmarks across specs/models and optionally publish to Arize Phoenix."""
    from ara.core.evals import run_eval_suite
    from ara.settings import get_settings

    settings = get_settings()
    resolved_agents = list(agent) if agent else [settings.agent]
    resolved_models: list[str | None] = list(model) if model else [settings.model]
    should_publish = phoenix or bool(phoenix_url)

    try:
        report = asyncio.run(
            run_eval_suite(
                agents=resolved_agents,
                models=resolved_models,
                cases_path=cases,
                case_ids=case,
                dataset_name=dataset,
                publish_phoenix=should_publish,
                phoenix_url=phoenix_url,
            )
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[bold red]{escape(str(exc))}[/bold red]")
        raise typer.Exit(code=1) from None

    if json_output:
        sys.stdout.write(report.model_dump_json(indent=2) + "\n")
        sys.stdout.flush()
    else:
        table = Table(title=f"Ara Eval Summary ({report.dataset_name})")
        table.add_column("Agent", style="bold cyan")
        table.add_column("Model", style="magenta")
        table.add_column("Pass", justify="right")
        table.add_column("Score", justify="right")
        table.add_column("P50", justify="right", style="dim")
        table.add_column("Errors", justify="right")

        from rich.text import Text

        for s in report.summaries:
            if s.cases_total == 0:
                pass_cell = "[dim]skipped (0/0)[/dim]"
                score_cell = "—"
            else:
                pass_style = "green" if s.cases_passed == s.cases_total else "yellow"
                pass_cell = f"[{pass_style}]{s.cases_passed}/{s.cases_total} ({s.pass_rate * 100:.0f}%)[/{pass_style}]"
                score_cell = f"{s.avg_score:.2f}"
            err_style = "bold red" if s.errors else "dim"
            table.add_row(
                Text(s.agent),
                Text(s.model),
                pass_cell,
                score_cell,
                f"{s.latency_p50_ms}ms",
                f"[{err_style}]{s.errors}[/{err_style}]",
            )
        console.print(table)

        if report.phoenix_dataset_id and not report.phoenix_error:
            console.print(
                f"[green]Published to Phoenix[/green] ({escape(str(report.phoenix_url or ''))}): "
                f"dataset={escape(report.phoenix_dataset_id)}, annotations={report.phoenix_annotations_sent}"
            )
        elif report.phoenix_dataset_id and report.phoenix_error:
            console.print(
                f"[yellow]Partially published to Phoenix[/yellow] "
                f"(dataset={escape(report.phoenix_dataset_id)}, annotations={report.phoenix_annotations_sent}): "
                f"{escape(report.phoenix_error)}"
            )
        elif report.phoenix_error:
            console.print(f"[bold red]Phoenix publish failed:[/bold red] {escape(report.phoenix_error)}")

    if any(not r.passed for r in report.results) or (should_publish and bool(report.phoenix_error)):
        raise typer.Exit(code=1)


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
    """List available agent YAML specs in ara-core/src/ara/agents/."""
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
