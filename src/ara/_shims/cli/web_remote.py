"""Remote Pax Web UI launcher using Pax private runtime/web internals.

SHIM(pydantic-ai-pax): Reaches into private `pydantic_ai_pax.cli.web._serve_web`,
`create_shell`, `SessionWorkspace`, and monkey-patches `shell.process.live.build`
to serve Pax's Web UI with Ara's agent and plugins (omitting `coder`) on a
remotely reachable non-wildcard host (`WebPlugin` rejects `0.0.0.0`/`::`).
Remove when: Pax exposes a public `serve_web()` API supporting custom agents,
plugin selection, bind-host overrides, and `open_browser=False`.
"""

import asyncio
import os
import socket
from pathlib import Path
from typing import Any

import typer
from rich.console import Console

from ara._shims.cli._session import prepare_pax_session
from ara._shims.cli.passthrough import extract_pax_session_options
from ara.settings import get_settings, load_dotenv_into_environ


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
    settings = get_settings()
    configured = explicit_host or settings.web_host
    if configured:
        return configured.strip(), "configured"

    if settings.ssh_server_ip:
        return settings.ssh_server_ip, "SSH_CONNECTION"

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
    extra_args: list[str],
    console: Console,
) -> None:
    """Serve Pax's Web UI with Ara's agent & custom providers on a remotely reachable host."""
    from pydantic_ai.usage import UsageLimits
    from pydantic_ai_pax.__main__ import quiet_telemetry_logs
    from pydantic_ai_pax.cli.web import _serve_web
    from pydantic_ai_pax.config.project_settings import (
        load_project_settings,
        with_current_approvals,
    )
    from pydantic_ai_pax.runtime.session_runtime import create_shell
    from pydantic_ai_pax.runtime.session_workspace import SessionWorkspace

    load_dotenv_into_environ()
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

    try:
        parsed, _ = extract_pax_session_options(extra_args)
    except ValueError as exc:
        console.print(f"[bold red]{exc}[/bold red]")
        raise typer.Exit(code=1) from None

    host, host_source = detect_remote_host(web_host)
    try:
        ctx = prepare_pax_session(
            agent_target=agent_target,
            model_override=model_override,
            database=parsed.database,
            request_limit=parsed.request_limit,
            web_settings={"host": host, "port": port, "open_browser": False},
        )
    except ValueError as exc:
        console.print(f"[bold red]{exc}[/bold red]")
        raise typer.Exit(code=1) from None

    launched_in = Path.cwd().resolve()

    def _make_shell(
        *,
        proj: Any,
        workspace: Path | None,
        shell_console: Console,
        process: Any = None,
    ) -> Any:
        settings = ctx.build_settings(proj)
        sh = create_shell(
            ctx.agent,
            deps=None,
            plugins=(),
            usage_limits=UsageLimits(request_limit=settings.request_limit),
            console=shell_console,
            settings=settings,
            store=ctx.store if process is None else None,
            builtin_plugins=ctx.plugins if process is None else (),
            project=proj,
            headless=True,
            workspace=workspace,
            process=process,
            signals=process is None,
            settings_for=ctx.build_settings,
        )
        SessionWorkspace(
            session=sh.session,
            context=sh.context,
            loader=sh.loader,
            status=sh.status,
            settings=ctx.build_settings,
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
        shell = _make_shell(proj=ctx.project, workspace=None, shell_console=console)
        with open(os.devnull, "w", encoding="utf-8") as sink:
            shell.process.live.build = lambda directory: _make_shell(
                proj=(
                    with_current_approvals(ctx.project, store=ctx.store)
                    if directory in (None, launched_in)
                    else load_project_settings(directory, store=ctx.store)
                ),
                workspace=directory or launched_in,
                shell_console=Console(file=sink, force_terminal=False),
                process=shell.process,
            )
            await _serve_web(
                shell,
                console=console,
                resume=parsed.resolved_resume,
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
