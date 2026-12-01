"""YAML-driven Pydantic AI agent loader for launching Pydantic AI agents with Pydantic Pax.

Launch with Ara's CLI (forwards all Pax flags and commands):
    uv run ara
    uv run ara -m anthropic:claude-sonnet-4-6

Or launch directly with Pax:
    uv run pax --agent ara.main:agent
    uv run pax --agent ara.main:agent -m anthropic:claude-sonnet-4-6

Pax imports this module and grabs the module-level `agent` instance (never call
`agent.run_sync()` at top level, or it will execute during import).
"""

from pathlib import Path

from pydantic_ai import Agent
from pydantic_ai.agent.spec import AgentSpec
from pydantic_ai.models import Model

from ara._shims.main._spec import AGENTS_DIR, build_agent_from_spec
from ara.settings import get_settings


def load_agent(
    path: Path,
    *,
    model: str | Model | None = None,
) -> Agent[None, str]:
    """Load an Agent from a YAML spec, dynamically resolving Harness capabilities."""
    return build_agent_from_spec(AgentSpec.from_file(path), model=model)


_settings = get_settings()

# SHIM(pydantic-ai-pax): Pax loads custom agents by importing `ara.main:agent`, so
# CLI flags (`-a` and headless `-m <ara-provider>`) are passed across the import
# boundary via `ARA_AGENT` and `ARA_MODEL`.
# Remove when: `pax --agent` supports passing agent factory kwargs or plugins.
# Note: Pax attaches a `LocalWorkspace` for the launch directory automatically.
# Outside Pax, pass `capabilities=[LocalWorkspace(".")]` when running `agent`.
agent = load_agent(
    AGENTS_DIR / f"{_settings.agent}.yaml",
    model=_settings.model,
)
