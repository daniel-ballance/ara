"""YAML-driven Pydantic AI agent loader.

Loads declarative specs from `ara-core/src/ara/agents/*.yaml` (used by `ara`, `ara serve`,
and programmatic callers).

Launch with Ara's CLI:
    uv run ara
    uv run ara -a py -m anthropic:claude-sonnet-4-6
    uv run ara serve --port 8000
"""

from pathlib import Path

from pydantic_ai import Agent
from pydantic_ai.agent.spec import AgentSpec
from pydantic_ai.models import Model

from ara._shims.main._spec import AGENTS_DIR, build_agent_from_spec

__all__ = ["AGENTS_DIR", "load_agent"]


def load_agent(
    path: Path,
    *,
    model: str | Model | None = None,
) -> Agent[None, str]:
    """Load an Agent from a YAML spec, dynamically resolving Harness capabilities."""
    return build_agent_from_spec(AgentSpec.from_file(path), model=model)
