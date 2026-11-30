"""Remote Pax Web UI launcher using Pax private runtime/web internals.

SHIM(pydantic-ai-pax): Reaches into private `pydantic_ai_pax.cli.web._serve_web`,
`create_shell`, `SessionWorkspace`, and monkey-patches `shell.process.live.build`
to serve Pax's Web UI with Ara's agent and plugins (omitting `coder`) on a
remotely reachable non-wildcard host (`WebPlugin` rejects `0.0.0.0`/`::`).
Remove when: Pax exposes a public `serve_web()` API supporting custom agents,
plugin selection, bind-host overrides, and `open_browser=False`.
"""

import argparse
import asyncio
import os
import socket
from pathlib import Path
from typing import Any

from rich.console import Console


def detect_remote_host(explicit_host: str | None = None) -> tuple[str, str]:
    """Choose a single non-wildcard bind address reachable from a remote SSH client.

    Pax's `WebPlugin` intentionally rejects `0.0.0.0`/`::` so its `Host`/`Origin`
    guard can validate the exact address. Detection priority:
      1. Explicit `--web-host` or `ARA_WEB_HOST`.
      2. Server IP from `SSH_CONNECTION` (guarantees the exact Tailscale/LAN
         interface the current SSH session arrived on).
      3. Outbound interface IP via non-transmitting UDP socket probe.
      4. Fallback to `127.0.0.1` (for SSH local port forwarding).
    """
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


def launch_web_remote(
    *,
    agent_target: str,
    model_override: str | None,
    web_host: str | None,
    port: int,
    ask_user: bool,
    extra_args: list[str],
    console: Console,
) -> None:
    """Serve Pax's Web UI with Ara's agent & custom providers on a remotely reachable host."""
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

    from ara._shims.cli import ARA_PROVIDERS_PLUGIN_FACTORY
    from ara.providers import ensure_initial_models_synced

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

    host, host_source = detect_remote_host(web_host)
    loaded_agent = import_agent(agent_target)
    store = SettingsStore(parsed.database)
    store.path = store.path.resolve()
    project = load_project_settings(Path.cwd(), store=store)
    ensure_initial_models_synced(store)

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
