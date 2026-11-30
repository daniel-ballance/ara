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
from pathlib import Path
from typing import Any

import typer
from rich.console import Console

from ara._shims.cli.passthrough import exec_pax, extract_pax_session_options
from ara.settings import get_settings, load_dotenv_into_environ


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
    from pydantic_ai_pax.cli.agent_import import import_agent
    from pydantic_ai_pax.config import resolve_settings
    from pydantic_ai_pax.config.project_settings import load_project_settings
    from pydantic_ai_pax.config.settings_store import SettingsStore
    from pydantic_ai_pax.ui.stderr_relay import relay_stderr

    from ara._shims.cli import build_ara_pax_plugins, extract_agent_metadata
    from ara.providers import ensure_initial_models_synced

    load_dotenv_into_environ()
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"

    try:
        parsed, unknown = extract_pax_session_options(extra_args)
    except ValueError as exc:
        (console or Console()).print(f"[bold red]{exc}[/bold red]")
        raise typer.Exit(code=1) from None

    # If any unfamiliar Pax flag was passed, fall back to Pax's native CLI.
    if unknown:
        passthrough = [*extra_args]
        if model_override is not None:
            passthrough = ["-m", model_override, *passthrough]
        exec_pax(["--agent", agent_target, *passthrough])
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
    try:
        ara_plugins = build_ara_pax_plugins(
            agent_metadata=extract_agent_metadata(loaded_agent),
            configured_plugins=get_settings().pax_plugins,
        )
    except ValueError as exc:
        (console or Console()).print(f"[bold red]{exc}[/bold red]")
        raise typer.Exit(code=1) from None

    # Auto-populate Pax's `/model` menu on first launch for any signed-in Ara
    # provider that has no saved models in `store` yet.
    ensure_initial_models_synced(store)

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
                resume=parsed.resolved_resume,
                load_plugins=True,
                session_id=parsed.session_id,
                fork_session=parsed.fork_session,
                settings_for=_build_settings,
            )
        )
