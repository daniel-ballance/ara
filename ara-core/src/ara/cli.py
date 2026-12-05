"""Typer + Rich CLI for Ara (`ara-core`, Textual AG-UI TUI, and Web UI server).

Examples:
    uv run ara                                  # launch Ara's Textual AG-UI TUI
    uv run ara -c                               # continue the most recent session in this workspace
    uv run ara --resume <id>                    # resume a specific saved session (prefix OK)
    uv run ara -a py -m chatgpt:gpt-6.2-sol     # pick agent & model
    uv run ara run "Explain this repo"          # headless non-interactive run (UI-free stdout)
    uv run ara run "Summarize" --json           # stream raw AG-UI 1.0 NDJSON events to stdout
    uv run ara serve --port 8000                # serve the Web UI (`/`) & AG-UI 1.0 HTTP SSE API
    uv run ara sessions [show|fork|delete]      # list, inspect, fork, or delete saved sessions
    uv run ara pkg [install|list|check|...]     # manage extension packages in Ara's uv overlay
    uv run ara trust [path] [--revoke]          # approve or revoke workspace trust
    uv run ara perf [--since 24h] [--url ...]   # inspect recent turn & worker performance
    uv run ara logs [-n 30] [--level ERROR]     # inspect unified JSONL logs
    uv run ara eval -a py --phoenix             # run coding-agent benchmarks
    uv run ara list                             # list available YAML agent specs
    uv run ara providers [--models]             # show subscription providers & auth status
    uv run ara login chatgpt                    # sign in to a subscription provider
"""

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

AGENTS_DIR = Path(__file__).parent / "agents"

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
    from ara.core.server import _resolve_web_dir, serve_agui
    from ara.settings import get_settings

    settings = get_settings()
    resolved_agent = agent or settings.agent
    resolved_host = host or settings.server.host
    resolved_port = port if port is not None else settings.server.port
    has_auth = bool(token or settings.server.token)
    auth_note = " [dim](Bearer auth enabled)[/dim]" if has_auth else ""
    base_url = f"http://{resolved_host}:{resolved_port}"
    if web and _resolve_web_dir(settings.server.web_dir) is not None:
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
            project_mode=project_mode, project_id=project_id, chats_worker=chats_worker,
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
        table.add_column("Latency P50 / P95", justify="right")
        table.add_column("TTFT P50 / P95", justify="right")
        table.add_column("Mean tok/s", justify="right")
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
                f"{s.latency_p50_ms} / {_perf_value(s.latency_p95_ms)} ms",
                f"{_perf_value(s.ttft_p50_ms)} / {_perf_value(s.ttft_p95_ms)} ms (n={s.ttft_cases})",
                f"{_perf_value(s.avg_tokens_per_sec)} (n={s.rate_cases})",
                f"[{err_style}]{s.errors}[/{err_style}]",
            )
        console.print(table)

        if report.results:
            cases_table = Table(
                "Case", "Agent / Model", "Wall ms", "Active ms", "TTFT ms", "First event ms",
                "Lag ms", "In / Out / Total tokens", "Tok/s", "Tools", title="Eval Case Performance",
            )
            for result in report.results:
                cases_table.add_row(
                    Text(result.case_id), Text(f"{result.agent} / {result.model}"),
                    str(result.duration_ms), _perf_value(result.active_duration_ms),
                    _perf_value(result.ttft_ms), _perf_value(result.first_event_ms),
                    _perf_value(result.loop_lag_max_ms),
                    " / ".join(_perf_value(value) for value in (
                        result.input_tokens, result.output_tokens, result.total_tokens,
                    )),
                    _perf_value(result.tokens_per_sec), _perf_value(result.tool_calls_count),
                )
            console.print(cases_table)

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


def _perf_value(value: float | int | None) -> str:
    if value is None:
        return "—"
    return str(value) if isinstance(value, int) else f"{value:.1f}"


@app.command("perf")
def show_perf(
    limit: Annotated[int, typer.Option(help="Maximum number of turns and worker spawns to include.")] = 50,
    since: Annotated[
        str | None,
        typer.Option(help="Relative window (e.g. '30m', '24h', '7d') or offset-aware ISO-8601 timestamp."),
    ] = None,
    model: Annotated[str | None, typer.Option(help="Filter turns by model.")] = None,
    agent: Annotated[str | None, typer.Option(help="Filter turns by agent.")] = None,
    service: Annotated[str | None, typer.Option(help="Filter by service name (e.g. 'ara', 'ara-core', 'ara-tui').")] = None,
    slow: Annotated[int, typer.Option(help="Number of slow turns to display.")] = 5,
    json_output: Annotated[bool, typer.Option("--json", help="Emit the full report as JSON.")] = False,
    url: Annotated[str | None, typer.Option(help="Read from a running server or project base URL.")] = None,
    token: Annotated[
        str | None,
        typer.Option(help="Bearer token for a live server (defaults to ARA_TUI_TOKEN / ARA_SERVER_TOKEN)."),
    ] = None,
) -> None:
    """Inspect recent turn performance from local logs or a running Ara server."""
    import re
    from datetime import UTC, datetime, timedelta

    from ara.perf_summary import PerfQuery, PerfReport, build_trace_url, http_base_url, read_log_perf

    try:
        relative = re.fullmatch(r"([0-9]+)([smhd])", since or "")
        if relative:
            count, unit = relative.groups()
            seconds = int(count) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
            since = (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()
        query = PerfQuery(
            limit=limit, since=since, model=model, agent=agent, service=service, slow=slow,
        )
        base = http_base_url(url) if url is not None else None
    except (ValueError, OverflowError):
        typer.echo("Invalid performance options. Check --help for accepted values.", err=True)
        raise typer.Exit(code=2) from None

    if base is None:
        report = read_log_perf(query)
    else:
        from ara.providers._http import managed_async_http_client
        from ara.settings import get_settings

        async def fetch() -> PerfReport:
            bearer = token
            if bearer is None and (configured_token := get_settings().tui.token) is not None:
                bearer = configured_token.get_secret_value()
            headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
            async with asyncio.timeout(10.0), managed_async_http_client(timeout=10.0) as client:
                response = await client.get(
                    f"{base}/debug/perf", headers=headers, params=query.params(), follow_redirects=False,
                )
                if not 200 <= response.status_code < 300:
                    typer.echo(f"Performance request failed (HTTP {response.status_code}).", err=True)
                    raise typer.Exit(code=1)
                result = PerfReport.model_validate_json(response.content)
                if result.source != "runtime":
                    raise ValueError("Unexpected report source")
                return result

        try:
            report = asyncio.run(fetch())
        except typer.Exit:
            raise
        except Exception:
            typer.echo("Could not read a performance report from the server.", err=True)
            raise typer.Exit(code=1) from None

    if json_output:
        typer.echo(report.model_dump_json(indent=2))
        return

    from rich.panel import Panel
    from rich.style import Style
    from rich.text import Text

    window = report.query
    overview = [
        f"Source: {report.source}",
        f"Window: newest {window.limit} · Since: {window.since.isoformat() if window.since else '—'}",
        *(f"{name.title()}: {value}" for name in ("service", "agent", "model")
          if (value := getattr(window, name)) is not None),
    ]
    if report.files_scanned is not None:
        oldest = report.oldest_ts.isoformat() if report.oldest_ts else "—"
        overview.append(f"Files scanned: {report.files_scanned} · Oldest observed: {oldest}")
    if report.snapshot is not None:
        enabled = "enabled" if report.snapshot.enabled else "disabled"
        overview.append(f"Collection: {enabled} · Active turns: {report.snapshot.active_turns}")
    if report.memory is not None:
        overview.append(
            f"RSS: {_perf_value(report.memory.rss_mb)} MiB · Peak: {_perf_value(report.memory.peak_rss_mb)} MiB"
        )
    turns = report.summary.turns
    overview.append(f"Turns: {turns.count} · Legacy: {turns.legacy_count}")
    overview.append("Outcomes: " + ", ".join(f"{name} {n}" for name, n in turns.outcomes.items()))
    console.print(Panel(Text("\n".join(overview)), title="Ara Performance"))

    def print_metrics(title: str, metrics) -> None:
        table = Table("Metric", "n", "P50", "P95", "Max", "Mean", title=title)
        for name, metric in metrics.items():
            table.add_row(
                Text(name), str(metric.n), *(_perf_value(v) for v in (metric.p50, metric.p95, metric.max, metric.mean)),
            )
        console.print(table)

    print_metrics("Turn Metrics", turns.metrics)
    if report.summary.by_target:
        targets = Table("Service", "Agent", "Model", "Turns", "Duration P95 ms", "TTFT P95 ms", title="Targets")
        for target in report.summary.by_target:
            duration = target.metrics.get("duration_ms")
            ttft = target.metrics.get("ttft_ms")
            targets.add_row(
                Text(target.service), Text(target.agent if target.agent is not None else "—"),
                Text(target.model if target.model is not None else "—"), str(target.count),
                _perf_value(duration.p95 if duration else None), _perf_value(ttft.p95 if ttft else None),
            )
        console.print(targets)
    if report.summary.slowest:
        slowest = Table("Duration ms", "Service / Agent / Model", "Thread", "Run", "Trace", title="Slowest Turns")
        for turn in report.summary.slowest:
            link = Text("—")
            if turn.trace_url:
                prefix, separator, _ = turn.trace_url.rpartition("/redirects/traces/")
                if separator and build_trace_url(prefix, turn.trace_id) == turn.trace_url:
                    link = Text("Open trace", style=Style(link=turn.trace_url))
            slowest.add_row(
                _perf_value(turn.duration_ms), Text(f"{turn.service} / {turn.agent or '—'} / {turn.model or '—'}"),
                Text(turn.thread_id or "—"), Text(turn.run_id or "—"), link,
            )
        console.print(slowest)
    if (spawns := report.summary.worker_spawns) is not None:
        console.print(Text(
            f"Worker spawns: {spawns.count} · "
            + ", ".join(f"{name} {n}" for counts in (spawns.outcomes, spawns.worker_kinds) for name, n in counts.items())
        ))
        print_metrics("Worker Spawn Metrics", {
            "duration_ms": spawns.duration_ms, "launch_ms": spawns.launch_ms,
            "ready_ms": spawns.ready_ms, "health_attempts": spawns.health_attempts,
        })
    if report.workers is not None:
        workers = Table("Project", "Status", "Active Turns", "Measured Turns", title="Workers")
        for worker in report.workers:
            workers.add_row(
                Text(worker.project_id), worker.status, _perf_value(worker.active_turns),
                _perf_value(worker.turns.count if worker.turns is not None else None),
            )
        console.print(workers)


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


# ── Workspace Trust & Package Overlay (`ara trust`, `ara pkg`) ───────────────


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


pkg_app = typer.Typer(
    name="pkg",
    help="Install, inspect, enable, disable, and check Ara extension packages.",
    no_args_is_help=True,
)
app.add_typer(pkg_app, name="pkg")


@pkg_app.command("install")
def pkg_install(
    spec: Annotated[str, typer.Argument(help="Package spec, local path, wheel, or git URL.")],
    editable: Annotated[
        bool,
        typer.Option("-e", "--editable", help="Install a local package in editable mode."),
    ] = False,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Run uv offline without network access."),
    ] = False,
) -> None:
    """Install a Python package into Ara's user-level uv overlay."""
    from ara.packages import install_package

    res = install_package(spec, editable=editable, cwd=Path.cwd(), offline=offline)
    if res.stdout.strip():
        console.print(res.stdout.strip())
    if not res.ok:
        if res.stderr.strip():
            console.print(f"[bold red]{res.stderr.strip()}[/bold red]")
        raise typer.Exit(code=res.returncode or 1)
    console.print(f"[bold green]Installed[/bold green] {spec} into Ara overlay.")


@pkg_app.command("remove")
def pkg_remove(
    name: Annotated[str, typer.Argument(help="Distribution name to remove from the overlay.")],
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Run uv offline without network access."),
    ] = False,
) -> None:
    """Remove an installed package from Ara's user-level uv overlay."""
    from ara.packages import remove_package

    res = remove_package(name, offline=offline)
    if res.stdout.strip():
        console.print(res.stdout.strip())
    if not res.ok:
        if res.stderr.strip():
            console.print(f"[bold red]{res.stderr.strip()}[/bold red]")
        raise typer.Exit(code=res.returncode or 1)
    console.print(f"[bold green]Removed[/bold green] {name} from Ara overlay.")


@pkg_app.command("update")
def pkg_update(
    name: Annotated[
        str | None,
        typer.Argument(help="Optional package name to upgrade (defaults to all overlay packages)."),
    ] = None,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Run uv offline without network access."),
    ] = False,
) -> None:
    """Upgrade one or all packages in Ara's user-level uv overlay."""
    from ara.packages import update_package

    res = update_package(name, offline=offline)
    if res.stdout.strip():
        console.print(res.stdout.strip())
    if not res.ok:
        if res.stderr.strip():
            console.print(f"[bold red]{res.stderr.strip()}[/bold red]")
        raise typer.Exit(code=res.returncode or 1)
    console.print(f"[bold green]Updated[/bold green] {name or 'all overlay packages'}.")


@pkg_app.command("list")
def pkg_list(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print machine-readable JSON."),
    ] = False,
) -> None:
    """List installed Ara extension packages and entry points."""
    import json

    from ara.packages import list_installed_packages

    pkgs = list_installed_packages(Path.cwd())
    if json_output:
        typer.echo(json.dumps([p.to_dict() for p in pkgs], indent=2))
        return

    if not pkgs:
        console.print("[dim]No Ara extension packages installed.[/dim]")
        return

    table = Table(title="Ara Extension Packages")
    table.add_column("Package", style="bold cyan")
    table.add_column("Version")
    table.add_column("Location")
    table.add_column("Status")
    table.add_column("Entry Points")
    for p in pkgs:
        eps = [
            *(f"plugin:{x}" for x in p.plugins),
            *(f"tui:{x}" for x in p.tui),
            *(f"resources:{x}" for x in p.resources),
        ]
        table.add_row(
            p.name,
            p.version,
            "overlay" if p.in_overlay else "host",
            "[green]enabled[/green]" if p.enabled else "[yellow]disabled[/yellow]",
            ", ".join(eps) or "—",
        )
    console.print(table)


@pkg_app.command("enable")
def pkg_enable(
    name: Annotated[str, typer.Argument(help="Extension name to enable.")],
    workspace: Annotated[
        bool,
        typer.Option("--workspace", help="Write toggle to `<cwd>/.ara.toml` instead of user config."),
    ] = False,
) -> None:
    """Enable an extension in user or workspace config."""
    from ara.plugin_config import set_plugin_enabled

    written, warn = set_plugin_enabled(
        name, True, workspace_scope=workspace, project_dir=Path.cwd()
    )
    console.print(f"[bold green]Enabled[/bold green] {name!r} in {written}")
    if warn:
        console.print(f"[yellow]Warning:[/yellow] {warn}")


@pkg_app.command("disable")
def pkg_disable(
    name: Annotated[str, typer.Argument(help="Extension name to disable.")],
    workspace: Annotated[
        bool,
        typer.Option("--workspace", help="Write toggle to `<cwd>/.ara.toml` instead of user config."),
    ] = False,
) -> None:
    """Disable an extension in user or workspace config (disabled plugins are never imported)."""
    from ara.plugin_config import set_plugin_enabled

    if name == "ara":
        console.print("[bold red]Cannot disable reserved core extension 'ara'.[/bold red]")
        raise typer.Exit(code=1)
    written, warn = set_plugin_enabled(
        name, False, workspace_scope=workspace, project_dir=Path.cwd()
    )
    console.print(f"[yellow]Disabled[/yellow] {name!r} in {written}")
    if warn:
        console.print(f"[yellow]Warning:[/yellow] {warn}")


@pkg_app.command("check")
def pkg_check(
    path: Annotated[
        Path | None,
        typer.Argument(help="Optional specific plugin file or directory to validate."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print machine-readable JSON validation report."),
    ] = False,
) -> None:
    """Validate extensions in an isolated Python subprocess (without starting lifespans)."""
    import json

    from ara.packages import check_extensions_isolated

    report = check_extensions_isolated(Path.cwd(), target_path=path)
    if json_output:
        typer.echo(json.dumps(report, indent=2))
    else:
        loaded = report.get("loaded") or []
        canvas_templates = report.get("canvas_templates") or []
        errors = report.get("errors") or []
        console.print(f"Loaded extensions: {', '.join(loaded) or 'none'}")
        if canvas_templates:
            console.print(f"Canvas templates: {', '.join(canvas_templates)}")
        if report.get("untrusted_workspace") and report.get("untrusted_items"):
            console.print(
                f"[yellow]Untrusted project items:[/yellow] {', '.join(report['untrusted_items'])}"
            )
        for err in errors:
            console.print(f"[bold red]Error ({err.get('source', '?')}):[/bold red] {err.get('error', '')}")
        if report.get("ok"):
            console.print("[bold green]All extensions passed validation.[/bold green]")
    if not report.get("ok"):
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
