"""Direct Pax `chat()` launcher bypassing `pax --agent`.

SHIM(pydantic-ai-pax): `pax --agent` forces `load_plugins=False` (preventing
`AraProvidersPlugin` from loading), while stock `pax` loads the built-in `coder`
plugin (colliding with Ara's tools) and wraps agents in Pax's `CodeMode`. This
launcher invokes `chat()` directly with `builtin_plugins=(AraProvidersPlugin, ...)`
and forces `run.code_mode=False` / `run.speculative_code_mode=False`.
Remove when: `pax --agent` supports custom plugin lists without loading `coder`
and respects agent-owned `CodeMode`.
"""

import asyncio
import os

import typer
from rich.console import Console

from ara._shims.cli._session import prepare_pax_session
from ara._shims.cli.passthrough import exec_pax, extract_pax_session_options
from ara.settings import load_dotenv_into_environ


def launch_interactive(
    *,
    agent_target: str,
    model_override: str | None,
    extra_args: list[str],
    console: Console | None = None,
) -> None:
    """Start an interactive Pax `chat()` session with Ara's provider plugin enabled."""
    from pydantic_ai.usage import UsageLimits
    from pydantic_ai_pax import chat
    from pydantic_ai_pax.__main__ import quiet_telemetry_logs
    from pydantic_ai_pax.ui.stderr_relay import relay_stderr

    load_dotenv_into_environ()
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

    out = console or Console()
    try:
        parsed, unknown = extract_pax_session_options(extra_args)
    except ValueError as exc:
        out.print(f"[bold red]{exc}[/bold red]")
        raise typer.Exit(code=1) from None

    # If any unfamiliar Pax flag was passed, fall back to Pax's native CLI.
    if unknown:
        passthrough = [*extra_args]
        if model_override is not None:
            passthrough = ["-m", model_override, *passthrough]
        exec_pax(["--agent", agent_target, *passthrough])
        return

    try:
        ctx = prepare_pax_session(
            agent_target=agent_target,
            model_override=model_override,
            database=parsed.database,
            request_limit=parsed.request_limit,
        )
    except ValueError as exc:
        out.print(f"[bold red]{exc}[/bold red]")
        raise typer.Exit(code=1) from None

    with quiet_telemetry_logs(), relay_stderr():
        asyncio.run(
            chat(
                ctx.agent,
                deps=None,
                usage_limits=UsageLimits(request_limit=ctx.settings.request_limit),
                settings=ctx.settings,
                store=ctx.store,
                builtin_plugins=ctx.plugins,
                project=ctx.project,
                resume=parsed.resolved_resume,
                load_plugins=True,
                session_id=parsed.session_id,
                fork_session=parsed.fork_session,
                settings_for=ctx.build_settings,
            )
        )
