"""Shared Pax launcher bootstrap used by `interactive.py` and `web_remote.py`.

SHIM(pydantic-ai): `extract_agent_metadata()` reads private `agent._metadata`
because `pydantic_ai.Agent` does not expose a public `.metadata` property yet.
Remove when: `pydantic_ai.Agent` exposes a public `.metadata` property.

SHIM(pydantic-ai-pax): Shares `SettingsStore`, `load_project_settings`, and
`run.code_mode=False` / `run.speculative_code_mode=False` layering across both
direct Pax launchers so they stay in sync.
Remove when: Pax exposes a public launcher API supporting custom agents + plugins.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ara.plugins.pax import build_ara_pax_plugins
from ara.settings import get_settings


def extract_agent_metadata(agent: Any) -> Mapping[str, Any] | None:
    """Read static `metadata` attached to an `Agent` (e.g. from YAML `AgentSpec.metadata`)."""
    meta = getattr(agent, "metadata", None)
    if meta is None:
        meta = getattr(agent, "_metadata", None)
    return meta if isinstance(meta, Mapping) else None


@dataclass(frozen=True, kw_only=True)
class PaxLaunchContext:
    """Prepared agent, Pax store/project, settings builder, and plugin tuple."""

    agent: Any
    store: Any
    project: Any
    settings: Any
    build_settings: Callable[[Any], Any]
    plugins: tuple[Any, ...]


def prepare_pax_session(
    *,
    agent_target: str,
    model_override: str | None,
    database: Path | None,
    request_limit: int | None,
    web_settings: dict[str, Any] | None = None,
) -> PaxLaunchContext:
    """Import the Ara agent and prepare Pax store, settings, and non-colliding plugins."""
    from pydantic_ai_pax.cli.agent_import import import_agent
    from pydantic_ai_pax.config import resolve_settings
    from pydantic_ai_pax.config.project_settings import load_project_settings
    from pydantic_ai_pax.config.settings_store import SettingsStore

    from ara.providers import ensure_initial_models_synced

    loaded_agent = import_agent(agent_target)
    store = SettingsStore(database)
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
        if request_limit is not None:
            overrides["run.request_limit"] = request_limit
        resolved = resolve_settings(overrides, stored=True)
        return resolved.model_copy(update={"model": None}) if use_agent_model else resolved

    plugins = build_ara_pax_plugins(
        agent_metadata=extract_agent_metadata(loaded_agent),
        configured_plugins=get_settings().pax_plugins,
        web_settings=web_settings,
    )

    # Auto-populate Pax's `/model` menu on first launch for any signed-in Ara
    # provider that has no saved models in `store` yet.
    ensure_initial_models_synced(store)

    return PaxLaunchContext(
        agent=loaded_agent,
        store=store,
        project=project,
        settings=_build_settings(project),
        build_settings=_build_settings,
        plugins=plugins,
    )
