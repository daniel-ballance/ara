"""Direct Pax `chat()` launcher bypassing `pax --agent`.

SHIM(pydantic-ai-pax): `pax --agent` forces `load_plugins=False` (preventing
`AraProvidersPlugin` from loading), while stock `pax` loads the built-in `coder`
plugin (colliding with Ara's tools) and wraps agents in Pax's `CodeMode`. This
launcher invokes `chat()` directly with `builtin_plugins=(AraProvidersPlugin, ...)`
and forces `run.code_mode=False` / `run.speculative_code_mode=False`.
Remove when: `pax --agent` supports custom plugin lists without loading `coder`
and respects agent-owned `CodeMode`.
"""

import argparse
import asyncio
import os
from pathlib import Path
from typing import Any

from ara._shims.cli.passthrough import exec_pax


def launch_interactive(
    *,
    agent_target: str,
    model_override: str | None,
    ask_user: bool,
    extra_args: list[str],
) -> None:
    """Start an interactive Pax `chat()` session with Ara's provider plugin enabled."""
    from dotenv import find_dotenv, load_dotenv
    from pydantic_ai.usage import UsageLimits
    from pydantic_ai_pax import chat
    from pydantic_ai_pax.__main__ import quiet_telemetry_logs
    from pydantic_ai_pax.cli.agent_import import import_agent
    from pydantic_ai_pax.config import PluginSettings, resolve_settings
    from pydantic_ai_pax.config.project_settings import load_project_settings
    from pydantic_ai_pax.config.settings_store import SettingsStore
    from pydantic_ai_pax.ui.stderr_relay import relay_stderr

    from ara._shims.cli import ARA_PROVIDERS_PLUGIN_FACTORY
    from ara.providers import ensure_initial_models_synced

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
                resume=resume,
                load_plugins=True,
                session_id=parsed.session_id,
                fork_session=parsed.fork_session,
                settings_for=_build_settings,
            )
        )
