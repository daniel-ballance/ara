"""Typer + Rich CLI for Ara (`ara-core` + Textual AG-UI TUI).

Examples:
    uv run ara                                  # launch Ara's Textual AG-UI TUI
    uv run ara -a py                            # launch src/ara/agents/py.yaml
    uv run ara -m chatgpt:gpt-6.2-sol           # override model (or x:, claude:, google-ai:, anthropic:, etc.)
    uv run ara -p "Explain this repo"           # launch TUI with an initial prompt
    uv run ara --url http://127.0.0.1:8000/ag-ui # attach TUI to a running `ara serve` server
    uv run ara serve --port 8000                # serve ara-core over AG-UI 1.0 HTTP SSE
    uv run ara list                             # list available YAML agent specs
    uv run ara providers                        # show Ara's subscription providers & auth status
    uv run ara login chatgpt                    # sign in to a subscription provider (chatgpt, x, claude, google-ai)
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

# PEP 810 (Python 3.15): keep `uv run ara --help`, `list`, and `providers`
# instant by deferring heavy PyYAML / Textual / Pydantic AI imports until needed.
lazy import yaml

AGENTS_DIR = Path(__file__).parent / "agents"

console = Console()

app = typer.Typer(
    help="Launch Ara's Textual AG-UI TUI, serve ara-core over AG-UI 1.0, or manage subscription providers.",
    no_args_is_help=False,
)


def _start_tui(
    *,
    agent: str | None,
    model: str | None,
    url: str | None,
    permission_mode: str | None,
    prompt: str | None,
) -> None:
    from ara.tui.app import launch_tui

    try:
        launch_tui(
            agent_name=agent,
            model_override=model,
            url=url,
            permission_mode=permission_mode,
            initial_prompt=prompt,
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
) -> None:
    """Alias for launching Ara's Textual AG-UI TUI."""
    _start_tui(
        agent=agent,
        model=model,
        url=url,
        permission_mode=permission_mode,
        prompt=prompt,
    )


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
