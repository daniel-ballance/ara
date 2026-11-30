"""Typer + Rich CLI wrapper for launching Ara agents in Pydantic Pax.

Every Pax native flag and subcommand passes straight through:
    uv run ara                                  # interactive Pax with Ara's provider plugins
    uv run ara --web-remote                     # Pax Web UI bound to your SSH/LAN IP for remote browser access
    uv run ara -m x:grok-4.7                    # use The X Subscription (or any provider:model)
    uv run ara -p "Explain this repo"           # Pax headless mode
    uv run ara -c                               # continue last session
    uv run ara -a researcher                    # launch src/ara/agents/researcher.yaml
    uv run ara list                             # list available YAML agent specs
    uv run ara providers                        # show Ara's subscription providers & auth status
    uv run ara login x                          # sign in to The X Subscription via OAuth
    uv run ara sessions                         # Pax native subcommand (also config, plugins, update)
    uv run pax ...                              # Pax's own CLI remains completely untouched
"""

import asyncio
import os
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

# PEP 810 (Python 3.15): keep `uv run ara --help`, `list`, and `providers`
# instant by deferring heavy PyYAML / Pax launcher imports until needed.
lazy import yaml
from ara._shims.cli.passthrough import (
    PASSTHROUGH_SETTINGS,
    PaxPassthroughGroup,
    exec_pax,
    extract_model_arg,
    is_pax_no_agent_invocation,
    uses_pax_cli_only_flags,
)
lazy from ara._shims.cli.interactive import launch_interactive
lazy from ara._shims.cli.web_remote import launch_web_remote

AGENTS_DIR = Path(__file__).parent / "agents"

console = Console()

app = typer.Typer(
    cls=PaxPassthroughGroup,
    help="Launch Ara YAML agents in Pydantic Pax. All Pax flags and commands pass through.",
    no_args_is_help=False,
)


@app.callback(invoke_without_command=True, context_settings=PASSTHROUGH_SETTINGS)
def launch(
    ctx: typer.Context,
    agent: Annotated[
        str,
        typer.Option(
            "-a",
            "--agent",
            help="Agent YAML name in src/ara/agents/ (e.g. 'ara'), or a MODULE:ATTR path (e.g. 'ara.main:agent').",
        ),
    ] = "ara",
    web_remote: Annotated[
        bool,
        typer.Option(
            "--web-remote",
            help="Serve Pax's Web UI with Ara on your SSH/LAN IP (no local browser open).",
        ),
    ] = False,
    web_host: Annotated[
        str | None,
        typer.Option(
            "--web-host",
            help="Explicit bind IP for --web-remote (defaults to SSH_CONNECTION server IP).",
        ),
    ] = None,
    port: Annotated[
        int,
        typer.Option(
            "--port",
            help="Port for --web-remote (0 picks a free port).",
        ),
    ] = 0,
    no_askuser: Annotated[
        bool,
        typer.Option(
            "--no-askuser",
            help="Disable interactive AskUser multiple-choice prompts (enabled by default).",
        ),
    ] = False,
    refineoutput: Annotated[
        bool,
        typer.Option(
            "--refineoutput",
            help="Enable RefineOutput self-review pass before final responses (disabled by default).",
        ),
    ] = False,
    pax_help: Annotated[
        bool,
        typer.Option("--pax-help", help="Show Pax's full native CLI help and exit."),
    ] = False,
) -> None:
    """Start a Pax session with an Ara agent, forwarding any extra Pax flags."""
    if ctx.invoked_subcommand is not None:
        return

    if pax_help:
        exec_pax(["--help"])
        return

    extra = list(ctx.args)

    # Standalone Pax flags/commands (e.g. `--version`, `--web`, `--database ... config`)
    # cannot be combined with `--agent`, so forward them directly to Pax.
    if is_pax_no_agent_invocation(extra):
        if port != 0:
            extra = ["--port", str(port), *extra]
        exec_pax(extra)
        return

    # If the user passed `MODULE:ATTR` directly, forward it as-is; otherwise
    # resolve `<name>` to `src/ara/agents/<name>.yaml` via `ara.main:agent`.
    if ":" in agent:
        target = agent
    else:
        spec_path = AGENTS_DIR / f"{agent}.yaml"
        if not spec_path.is_file():
            console.print(f"[bold red]Agent spec not found:[/bold red] {spec_path}")
            console.print("Run [cyan]uv run ara list[/cyan] to see available agents.")
            raise typer.Exit(code=1)
        os.environ["ARA_AGENT"] = agent
        target = "ara.main:agent"

    if refineoutput:
        os.environ["ARA_REFINE_OUTPUT"] = "1"

    model_override, remaining = extract_model_arg(extra)

    if web_remote:
        launch_web_remote(
            agent_target=target,
            model_override=model_override,
            web_host=web_host,
            port=port,
            ask_user=not no_askuser,
            extra_args=remaining,
            console=console,
        )
        return

    # Headless (`-p`), worktree (`-w`), and third-party session imports delegate
    # to Pax's native CLI. If `-m` names an Ara custom provider (`x:...`), pass
    # it via `ARA_MODEL` so `ara.main:agent` resolves the Model instance even
    # though `pax --agent` runs with `load_plugins=False`.
    if uses_pax_cli_only_flags(remaining):
        from ara.providers import is_ara_model

        pax_argv = ["--agent", target, *remaining]
        if model_override is not None:
            if is_ara_model(model_override) and target == "ara.main:agent":
                os.environ["ARA_MODEL"] = model_override
            else:
                pax_argv = [*pax_argv, "-m", model_override]
        exec_pax(pax_argv)
        return

    launch_interactive(
        agent_target=target,
        model_override=model_override,
        ask_user=not no_askuser,
        extra_args=remaining,
        console=console,
    )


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
    sync: Annotated[
        bool,
        typer.Option(
            "--sync",
            help="Discover live models for signed-in providers and seed default /model settings in Pax.",
        ),
    ] = False,
    replace_codex: Annotated[
        bool,
        typer.Option(
            "--replace-codex",
            help="With --sync, migrate saved `openai-codex:*` models in Pax's /model menu to `chatgpt:*`.",
        ),
    ] = False,
) -> None:
    """Show Ara's custom subscription providers, extras, and sign-in status."""
    from ara.providers import (
        PROVIDERS,
        check_provider_status,
        replace_codex_models_in_pax,
        sync_models_to_pax,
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

    if sync:
        if not signed_in:
            console.print("[yellow]No signed-in providers to sync.[/yellow]")
            return

        async def _sync_all() -> None:
            for prefix in signed_in:
                models = await sync_models_to_pax(prefix)
                console.print(
                    f"[green]Synced {len(models)} `{prefix}:` models & default settings into Pax's /model menu.[/green]"
                )

        asyncio.run(_sync_all())

        if replace_codex:
            removed = replace_codex_models_in_pax()
            if removed:
                console.print(
                    f"[green]Replaced {removed} `openai-codex:*` entries with `chatgpt:*` in Pax's /model menu.[/green]"
                )
            else:
                console.print("[dim]No `openai-codex:*` entries found to replace.[/dim]")


@app.command("login")
def login(
    target: Annotated[
        str,
        typer.Argument(
            help="Provider to sign in to, e.g. 'chatgpt', 'x', 'x@work', 'claude', or 'google-ai'."
        ),
    ] = "x",
) -> None:
    """Sign in to an Ara subscription provider and populate Pax's `/model` menu."""
    from ara.providers import PROVIDERS, login_provider, sync_models_to_pax

    provider, sep, profile = target.partition("@")
    resolved_profile = profile or None if sep else None

    if provider not in PROVIDERS:
        names = ", ".join(f"[cyan]{p}[/cyan]" for p in PROVIDERS)
        console.print(
            f"[bold red]Unsupported provider for `ara login`:[/bold red] {provider!r}\n"
            f"Currently implemented: {names} (use `/login` inside Pax for Pax built-ins)."
        )
        raise typer.Exit(code=1)

    async def _do_login() -> tuple[str, list[str]]:
        msg = await login_provider(provider, profile=resolved_profile, console=console)
        models = await sync_models_to_pax(provider, profile=resolved_profile)
        return msg, models

    try:
        message, models = asyncio.run(_do_login())
    except Exception as exc:
        console.print(f"[bold red]Login failed:[/bold red] {exc}")
        raise typer.Exit(code=1) from None

    console.print(f"[bold green]{message}[/bold green]")
    console.print(f"[dim]Added {len(models)} models to Pax's /model menu.[/dim]")


# --- Pax native subcommands (forwarded without `--agent`) ---
# Registering these as thin Typer commands lets them appear in `ara --help` and
# pass all of their own flags/arguments (including `--help`) straight to Pax.


def _register_pax_command(name: str, help_text: str) -> None:
    @app.command(
        name, help=help_text, context_settings={**PASSTHROUGH_SETTINGS, "help_option_names": []}
    )
    def _forward(ctx: typer.Context) -> None:
        exec_pax([name, *ctx.args])


_register_pax_command("config", "Pax native: inspect or edit Pax configuration.")
_register_pax_command("plugins", "Pax native: manage Pax plugins.")
_register_pax_command("sessions", "Pax native: list live Pax sessions.")
_register_pax_command("update", "Pax native: update Pax.")
