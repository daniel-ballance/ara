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
import sys
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.table import Table
from typer.core import TyperGroup

# PEP 810 (Python 3.15): keep `uv run ara --help`, `list`, and `providers`
# instant by deferring heavy Pax / PyYAML / provider imports until needed.
lazy import yaml
lazy from pydantic_ai_pax.__main__ import main as pax_main

AGENTS_DIR = Path(__file__).parent / "agents"
ARA_PROVIDERS_PLUGIN_FACTORY = "ara.plugins.providers:AraProvidersPlugin"

# Pax forbids combining `--agent` with these standalone flags or subcommands.
_PAX_NO_AGENT_FLAGS = frozenset({"--version", "--update", "--web"})
_PAX_SUBCOMMANDS = frozenset({"config", "plugins", "sessions", "update"})
_PAX_VALUE_FLAGS = frozenset(
    {
        "-m",
        "--model",
        "-p",
        "--prompt",
        "--database",
        "--request-limit",
        "--session-id",
        "--port",
        "--token-file",
        "-x",
        "--plugin",
    }
)
# Flags that rely on Pax's full CLI entrypoint (headless runner, worktree
# management, or third-party session import) rather than direct `chat()`.
_PAX_CLI_ONLY_FLAGS = frozenset(
    {"-p", "--prompt", "-w", "--worktree", "--resume-claude", "--resume-codex", "-x", "--plugin"}
)

# Reuse Typer's passthrough settings on the root callback and Pax subcommands.
_PASSTHROUGH = {"allow_extra_args": True, "ignore_unknown_options": True}

console = Console()


def _is_pax_no_agent_invocation(args: list[str]) -> bool:
    """Return True when `args` targets a Pax command/flag that forbids `--agent`."""
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg in _PAX_NO_AGENT_FLAGS or arg in _PAX_SUBCOMMANDS:
            return True
        if arg in _PAX_VALUE_FLAGS:
            skip_next = True
    return False


def _uses_pax_cli_only_flags(args: list[str]) -> bool:
    """Return True when `args` asks for a Pax CLI feature (headless, worktree, etc.)."""
    return any(arg.split("=", 1)[0] in _PAX_CLI_ONLY_FLAGS for arg in args)


def _extract_model_arg(args: list[str]) -> tuple[str | None, list[str]]:
    """Pop `-m MODEL` / `--model MODEL` from `args`, returning `(model, remaining)`."""
    model: str | None = None
    remaining: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-m", "--model") and i + 1 < len(args):
            model = args[i + 1]
            i += 2
        elif arg.startswith("--model="):
            model = arg.split("=", 1)[1]
            i += 1
        else:
            remaining.append(arg)
            i += 1
    return model, remaining


class _PaxPassthroughGroup(TyperGroup):
    """Typer group that forwards unrecognized args straight to the root callback.

    By default, a Typer Group treats the first non-option token as a subcommand
    name—which breaks unknown value-taking flags like `-m model` or `-p "hello"`
    because Typer skips `-m` and looks up `model` as a subcommand. Checking
    `ctx._protected_args` before dispatching lets known commands (`list`,
    `providers`, `login`, `config`, `plugins`, `sessions`, `update`) run
    normally while keeping all other Pax arguments intact in `ctx.args`.
    """

    def invoke(self, ctx: typer.Context) -> Any:
        if ctx._protected_args and ctx._protected_args[0] not in self.commands:
            ctx.args = [*ctx._protected_args, *ctx.args]
            ctx._protected_args = []
        return super().invoke(ctx)


app = typer.Typer(
    cls=_PaxPassthroughGroup,
    help="Launch Ara YAML agents in Pydantic Pax. All Pax flags and commands pass through.",
    no_args_is_help=False,
)


def _exec_pax(argv: list[str]) -> None:
    """Invoke Pax's native entry point (`.env` loading, splash, CLI) with `argv`."""
    sys.argv = ["pax", *argv]
    pax_main()


def _launch_interactive(
    *,
    agent_target: str,
    model_override: str | None,
    ask_user: bool,
    extra_args: list[str],
) -> None:
    """Start an interactive Pax `chat()` session with Ara's provider plugin enabled.

    Using `chat()` directly (instead of `pax --agent`, which forces
    `load_plugins=False`) lets us register ONLY `AraProvidersPlugin`—so `/login x`,
    `/model x:grok-4.7`, and `/accounts` work mid-session without loading Pax's
    built-in `coder` tools or double-wrapping Ara's `CodeMode`.
    """
    import argparse

    from dotenv import find_dotenv, load_dotenv
    from pydantic_ai.usage import UsageLimits
    from pydantic_ai_pax import chat
    from pydantic_ai_pax.__main__ import quiet_telemetry_logs
    from pydantic_ai_pax.cli.agent_import import import_agent
    from pydantic_ai_pax.config import PluginSettings, resolve_settings
    from pydantic_ai_pax.config.project_settings import load_project_settings
    from pydantic_ai_pax.config.settings_store import SettingsStore
    from pydantic_ai_pax.ui.stderr_relay import relay_stderr

    dotenv_path = find_dotenv(usecwd=True)
    if dotenv_path and Path(dotenv_path).is_file():
        load_dotenv(dotenv_path)
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

    # Parse the interactive Pax session flags so `-c`, `--resume`, `--database`, etc. work.
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("-c", "--continue", dest="continue_session", action="store_true")
    parser.add_argument("--resume", nargs="?", const="")
    parser.add_argument("--session-id")
    parser.add_argument("--fork-session", action="store_true")
    parser.add_argument("--request-limit", type=int)
    parser.add_argument("--database", type=Path)
    parsed, unknown = parser.parse_known_args(extra_args)

    # If any unfamiliar Pax flag was passed, fall back to Pax's native CLI.
    if unknown:
        passthrough = [*extra_args]
        if model_override is not None:
            passthrough = ["-m", model_override, *passthrough]
        _exec_pax(["--agent", agent_target, *passthrough])
        return

    loaded_agent = import_agent(agent_target)
    store = SettingsStore(parsed.database)
    store.path = store.path.resolve()
    project = load_project_settings(Path.cwd(), store=store)

    # Layer Pax saved settings + project settings, forcing Pax's own code_mode
    # and speculative_code_mode off so it never double-wraps Ara's `CodeMode`.
    use_agent_model = loaded_agent.model is not None and model_override is None

    def _build_settings(proj: Any) -> Any:
        overrides: dict[str, Any] = {
            **store.overrides(),
            **proj.overrides,
            "run.code_mode": False,
            "run.speculative_code_mode": False,
        }
        if model_override is not None:
            overrides["model"] = model_override
        if parsed.request_limit is not None:
            overrides["run.request_limit"] = parsed.request_limit
        resolved = resolve_settings(overrides, stored=True)
        return resolved.model_copy(update={"model": None}) if use_agent_model else resolved

    settings = _build_settings(project)
    resume = "" if parsed.continue_session else parsed.resume
    builtin_plugins: list[PluginSettings] = [
        PluginSettings(id="ara_providers", factory=ARA_PROVIDERS_PLUGIN_FACTORY),
    ]
    if ask_user:
        builtin_plugins.append(
            PluginSettings(id="ask_user", factory="pydantic_ai_pax.builtin_plugins.ask_user_menu")
        )
    ara_plugins = tuple(builtin_plugins)

    # Auto-populate Pax's `/model` menu on first launch for any signed-in Ara
    # provider that has no saved models in `store` yet.
    _ensure_initial_models_synced(store)

    with quiet_telemetry_logs(), relay_stderr():
        asyncio.run(
            chat(
                loaded_agent,
                deps=None,
                usage_limits=UsageLimits(request_limit=settings.request_limit),
                settings=settings,
                store=store,
                builtin_plugins=ara_plugins,
                project=project,
                resume=resume,
                load_plugins=True,
                session_id=parsed.session_id,
                fork_session=parsed.fork_session,
                settings_for=_build_settings,
            )
        )


def _detect_remote_host(explicit_host: str | None = None) -> tuple[str, str]:
    """Choose a single non-wildcard bind address reachable from a remote SSH client.

    Pax's `WebPlugin` intentionally rejects `0.0.0.0`/`::` so its `Host`/`Origin`
    guard can validate the exact address. Detection priority:
      1. Explicit `--web-host` or `ARA_WEB_HOST`.
      2. Server IP from `SSH_CONNECTION` (guarantees the exact Tailscale/LAN
         interface the current SSH session arrived on).
      3. Outbound interface IP via non-transmitting UDP socket probe.
      4. Fallback to `127.0.0.1` (for SSH local port forwarding).
    """
    import socket

    from ara.settings import get_settings

    configured = explicit_host or get_settings().web_host
    if configured:
        return configured.strip(), "configured"

    ssh_conn = os.getenv("SSH_CONNECTION", "").split()
    if len(ssh_conn) >= 3 and ssh_conn[2]:
        return ssh_conn[2], "SSH_CONNECTION"

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("1.1.1.1", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip, "local interface"
    except OSError:
        pass

    return "127.0.0.1", "loopback fallback"


def _launch_web_remote(
    *,
    agent_target: str,
    model_override: str | None,
    web_host: str | None,
    port: int,
    ask_user: bool,
    extra_args: list[str],
) -> None:
    """Serve Pax's Web UI with Ara's agent & custom providers on a remotely reachable host."""
    import argparse

    from dotenv import find_dotenv, load_dotenv
    from pydantic_ai.usage import UsageLimits
    from pydantic_ai_pax.__main__ import quiet_telemetry_logs
    from pydantic_ai_pax.cli.agent_import import import_agent
    from pydantic_ai_pax.cli.web import _serve_web
    from pydantic_ai_pax.config import PluginSettings, resolve_settings
    from pydantic_ai_pax.config.project_settings import (
        load_project_settings,
        with_current_approvals,
    )
    from pydantic_ai_pax.config.settings_store import SettingsStore
    from pydantic_ai_pax.runtime.session_runtime import create_shell
    from pydantic_ai_pax.runtime.session_workspace import SessionWorkspace

    dotenv_path = find_dotenv(usecwd=True)
    if dotenv_path and Path(dotenv_path).is_file():
        load_dotenv(dotenv_path)
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--resume")
    parser.add_argument("--session-id")
    parser.add_argument("--fork-session", action="store_true")
    parser.add_argument("--request-limit", type=int)
    parser.add_argument("--database", type=Path)
    parsed, _ = parser.parse_known_args(extra_args)

    host, host_source = _detect_remote_host(web_host)
    loaded_agent = import_agent(agent_target)
    store = SettingsStore(parsed.database)
    store.path = store.path.resolve()
    project = load_project_settings(Path.cwd(), store=store)
    _ensure_initial_models_synced(store)

    use_agent_model = loaded_agent.model is not None and model_override is None

    def _build_settings(proj: Any) -> Any:
        overrides: dict[str, Any] = {
            **store.overrides(),
            **proj.overrides,
            "run.code_mode": False,
            "run.speculative_code_mode": False,
        }
        if model_override is not None:
            overrides["model"] = model_override
        if parsed.request_limit is not None:
            overrides["run.request_limit"] = parsed.request_limit
        resolved = resolve_settings(overrides, stored=True)
        return resolved.model_copy(update={"model": None}) if use_agent_model else resolved

    # Load Ara's providers + Pax's web UI + session persistence (no stock `coder` plugin).
    web_plugins = (
        PluginSettings(id="ara_providers", factory=ARA_PROVIDERS_PLUGIN_FACTORY),
        PluginSettings(id="persistence", factory="pydantic_ai_pax.runtime.sessions"),
        PluginSettings(
            id="web",
            factory="pydantic_ai_pax.builtin_plugins.web",
            settings={"host": host, "port": port, "open_browser": False, "ask_user": ask_user},
        ),
    )

    launched_in = Path.cwd().resolve()

    def _make_shell(
        *,
        proj: Any,
        workspace: Path | None,
        shell_console: Console,
        process: Any = None,
    ) -> Any:
        settings = _build_settings(proj)
        sh = create_shell(
            loaded_agent,
            deps=None,
            plugins=(),
            usage_limits=UsageLimits(request_limit=settings.request_limit),
            console=shell_console,
            settings=settings,
            store=store if process is None else None,
            builtin_plugins=web_plugins if process is None else (),
            project=proj,
            headless=True,
            workspace=workspace,
            process=process,
            signals=process is None,
            settings_for=_build_settings,
        )
        SessionWorkspace(
            session=sh.session,
            context=sh.context,
            loader=sh.loader,
            status=sh.status,
            settings=_build_settings,
            busy=sh.background_running,
        ).attach(sessions=sh.sessions, commands=sh.commands)
        return sh

    console.print(
        f"[bold cyan]Starting Ara remote Web UI[/bold cyan] "
        f"[dim](bind: {host} via {host_source}, open_browser=False)[/dim]"
    )
    if host == "127.0.0.1":
        console.print(
            "[dim]Tip: forward this port over SSH with "
            "`ssh -L <PORT>:127.0.0.1:<PORT> <host>`[/dim]"
        )

    async def _run() -> None:
        shell = _make_shell(proj=project, workspace=None, shell_console=console)
        with open(os.devnull, "w", encoding="utf-8") as sink:
            shell.process.live.build = lambda directory: _make_shell(
                proj=(
                    with_current_approvals(project, store=store)
                    if directory in (None, launched_in)
                    else load_project_settings(directory, store=store)
                ),
                workspace=directory or launched_in,
                shell_console=Console(file=sink, force_terminal=False),
                process=shell.process,
            )
            await _serve_web(
                shell,
                console=console,
                resume=parsed.resume,
                resume_from=None,
                session_id=parsed.session_id,
                fork_session=parsed.fork_session,
                port=port,
                token=None,
                restart=None,
            )

    with quiet_telemetry_logs():
        try:
            asyncio.run(_run())
        except KeyboardInterrupt:
            pass


@app.callback(invoke_without_command=True, context_settings=_PASSTHROUGH)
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
        _exec_pax(["--help"])
        return

    extra = list(ctx.args)

    # Standalone Pax flags/commands (e.g. `--version`, `--web`, `--database ... config`)
    # cannot be combined with `--agent`, so forward them directly to Pax.
    if _is_pax_no_agent_invocation(extra):
        if port != 0:
            extra = ["--port", str(port), *extra]
        _exec_pax(extra)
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

    model_override, remaining = _extract_model_arg(extra)

    if web_remote:
        _launch_web_remote(
            agent_target=target,
            model_override=model_override,
            web_host=web_host,
            port=port,
            ask_user=not no_askuser,
            extra_args=remaining,
        )
        return

    # Headless (`-p`), worktree (`-w`), and third-party session imports delegate
    # to Pax's native CLI. If `-m` names an Ara custom provider (`x:...`), pass
    # it via `ARA_MODEL` so `ara.main:agent` resolves the Model instance even
    # though `pax --agent` runs with `load_plugins=False`.
    if _uses_pax_cli_only_flags(remaining):
        from ara.providers import is_ara_model

        pax_argv = ["--agent", target, *remaining]
        if model_override is not None:
            if is_ara_model(model_override) and target == "ara.main:agent":
                os.environ["ARA_MODEL"] = model_override
            else:
                pax_argv = [*pax_argv, "-m", model_override]
        _exec_pax(pax_argv)
        return

    _launch_interactive(
        agent_target=target,
        model_override=model_override,
        ask_user=not no_askuser,
        extra_args=remaining,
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


def _ensure_initial_models_synced(store: Any) -> None:
    """Populate Pax's `/model` list once for any signed-in Ara provider missing entries."""
    from ara.providers import sync_models_to_pax
    from ara.providers._storage import JsonCredentialStore

    existing = store.models()
    prefixes_present = {m.partition(":")[0].partition("@")[0] for m in existing}

    to_sync: list[str] = []
    if "chatgpt" not in prefixes_present:
        try:
            from ara.providers.chatgpt import has_chatgpt_credentials

            if has_chatgpt_credentials()[0]:
                to_sync.append("chatgpt")
        except ImportError:
            pass
    if "x" not in prefixes_present and JsonCredentialStore().has("x"):
        to_sync.append("x")
    if "claude" not in prefixes_present:
        try:
            from ara.providers.claude import is_claude_authenticated

            if is_claude_authenticated():
                to_sync.append("claude")
        except ImportError:
            pass
    if "google-ai" not in prefixes_present:
        try:
            from ara.providers.google_ai import has_antigravity_credentials

            if has_antigravity_credentials():
                to_sync.append("google-ai")
        except ImportError:
            pass

    if not to_sync:
        return

    async def _run() -> None:
        for prefix in to_sync:
            await sync_models_to_pax(prefix, store=store)

    try:
        asyncio.run(_run())
    except Exception:
        pass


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
        if spec.prefix == "chatgpt":
            try:
                from ara.providers.chatgpt import has_chatgpt_credentials

                ok, source = has_chatgpt_credentials(store=store)
                if ok:
                    status = f"[green]signed in[/green] [dim]({source})[/dim]"
                    signed_in.append("chatgpt")
                else:
                    status = "[yellow]ready (not signed in)[/yellow]"
            except ImportError:
                status = "[dim]extra not installed[/dim]"
        elif spec.prefix == "x":
            if store.has("x"):
                status = "[green]signed in[/green]"
                signed_in.append("x")
            else:
                status = "[yellow]ready (not signed in)[/yellow]"
        elif spec.prefix == "claude":
            try:
                from ara.providers.claude import is_claude_authenticated, resolve_claude_binary

                binary = resolve_claude_binary()
                if is_claude_authenticated():
                    status = f"[green]signed in[/green] [dim]({binary.source})[/dim]"
                    signed_in.append("claude")
                else:
                    status = f"[yellow]installed ({binary.source}, not signed in)[/yellow]"
            except ImportError:
                status = "[dim]extra not installed[/dim]"
            except Exception as exc:
                status = f"[red]{exc}[/red]"
        elif spec.prefix == "google-ai":
            try:
                from ara.providers.google_ai import (
                    has_antigravity_credentials,
                    resolve_antigravity_binary,
                )

                binary = resolve_antigravity_binary()
                if has_antigravity_credentials():
                    status = f"[green]signed in[/green] [dim]({binary.source})[/dim]"
                    signed_in.append("google-ai")
                else:
                    status = f"[yellow]installed ({binary.source}, not signed in)[/yellow]"
            except ImportError:
                status = "[dim]extra not installed[/dim]"
            except Exception as exc:
                status = f"[red]{exc}[/red]"
        else:
            status = "[dim]planned[/dim]"
        table.add_row(f"{spec.prefix}:", f"uv sync --extra {spec.extra}", status, spec.summary)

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
    from ara.providers import sync_models_to_pax

    provider, sep, profile = target.partition("@")
    resolved_profile = profile or None if sep else None

    if provider == "chatgpt":
        from ara.providers.chatgpt import login_interactive as login_chatgpt

        async def _do_chatgpt() -> tuple[str, list[str]]:
            msg = await login_chatgpt(profile=resolved_profile, console=console)
            models = await sync_models_to_pax("chatgpt", profile=resolved_profile)
            return msg, models

        try:
            message, models = asyncio.run(_do_chatgpt())
        except Exception as exc:
            console.print(f"[bold red]Login failed:[/bold red] {exc}")
            raise typer.Exit(code=1) from None
        console.print(f"[bold green]{message}[/bold green]")
        console.print(f"[dim]Added {len(models)} models to Pax's /model menu.[/dim]")
        return

    if provider == "x":
        from ara.providers.x import login_interactive

        async def _do_x() -> tuple[str, list[str]]:
            msg = await login_interactive(profile=resolved_profile, console=console)
            models = await sync_models_to_pax("x", profile=resolved_profile)
            return msg, models

        try:
            message, models = asyncio.run(_do_x())
        except Exception as exc:
            console.print(f"[bold red]Login failed:[/bold red] {exc}")
            raise typer.Exit(code=1) from None
        console.print(f"[bold green]{message}[/bold green]")
        console.print(f"[dim]Added {len(models)} models to Pax's /model menu.[/dim]")
        return

    if provider == "claude":
        try:
            from ara.providers.claude import login_interactive as login_claude
        except ImportError:
            console.print(
                "[bold red]Missing `claude` extra.[/bold red] Run [cyan]uv sync --extra claude[/cyan] first."
            )
            raise typer.Exit(code=1) from None

        async def _do_claude() -> tuple[str, list[str]]:
            msg = await login_claude(console=console)
            models = await sync_models_to_pax("claude")
            return msg, models

        try:
            message, models = asyncio.run(_do_claude())
        except Exception as exc:
            console.print(f"[bold red]Login failed:[/bold red] {exc}")
            raise typer.Exit(code=1) from None
        console.print(f"[bold green]{message}[/bold green]")
        console.print(f"[dim]Added {len(models)} models to Pax's /model menu.[/dim]")
        return

    if provider == "google-ai":
        try:
            from ara.providers.google_ai import login_interactive as login_google_ai
        except ImportError:
            console.print(
                "[bold red]Missing `google-ai` extra.[/bold red] Run [cyan]uv sync --extra google-ai[/cyan] first."
            )
            raise typer.Exit(code=1) from None

        async def _do_google_ai() -> tuple[str, list[str]]:
            msg = await login_google_ai(console=console)
            models = await sync_models_to_pax("google-ai")
            return msg, models

        try:
            message, models = asyncio.run(_do_google_ai())
        except Exception as exc:
            console.print(f"[bold red]Login failed:[/bold red] {exc}")
            raise typer.Exit(code=1) from None
        console.print(f"[bold green]{message}[/bold green]")
        console.print(f"[dim]Added {len(models)} models to Pax's /model menu.[/dim]")
        return

    console.print(
        f"[bold red]Unsupported provider for `ara login`:[/bold red] {provider!r}\n"
        "Currently implemented: [cyan]chatgpt[/cyan], [cyan]x[/cyan], [cyan]claude[/cyan], [cyan]google-ai[/cyan] "
        "(use `/login` inside Pax for Pax built-ins)."
    )
    raise typer.Exit(code=1)


# --- Pax native subcommands (forwarded without `--agent`) ---
# Registering these as thin Typer commands lets them appear in `ara --help` and
# pass all of their own flags/arguments (including `--help`) straight to Pax.


def _register_pax_command(name: str, help_text: str) -> None:
    @app.command(name, help=help_text, context_settings={**_PASSTHROUGH, "help_option_names": []})
    def _forward(ctx: typer.Context) -> None:
        _exec_pax([name, *ctx.args])


_register_pax_command("config", "Pax native: inspect or edit Pax configuration.")
_register_pax_command("plugins", "Pax native: manage Pax plugins.")
_register_pax_command("sessions", "Pax native: list live Pax sessions.")
_register_pax_command("update", "Pax native: update Pax.")
