"""YAML-driven Pydantic AI agent loader.

Loads declarative specs from `ara-core/src/ara/agents/*.yaml` (used by `ara`, `ara serve`,
and programmatic callers).

Launch with Ara's CLI:
    uv run ara
    uv run ara -a py -m anthropic:claude-sonnet-4-6
    uv run ara serve --port 8000
"""

import logging
import time
from pathlib import Path

from pydantic_ai import Agent
from pydantic_ai.agent.spec import AgentSpec
from pydantic_ai.models import Model

from ara._shims.main._spec import AGENTS_DIR, _build_agent_from_spec
from ara.perf import measure_operation

logger = logging.getLogger(__name__)

__all__ = ["AGENTS_DIR", "load_agent"]


def load_agent(
    path: Path,
    *,
    model: str | Model | None = None,
) -> Agent[None, str]:
    """Load an Agent from a YAML spec, dynamically resolving Harness capabilities."""
    with measure_operation("agent.load", logger, root_level=logging.INFO) as timing:
        started = time.monotonic() if timing is not None else 0.0
        try:
            spec = AgentSpec.from_file(path)
        finally:
            if timing is not None:
                timing["parse_ms"] = (time.monotonic() - started) * 1000
        started = time.monotonic() if timing is not None else 0.0
        try:
            return _build_agent_from_spec(spec, model=model)
        finally:
            if timing is not None:
                timing["build_ms"] = (time.monotonic() - started) * 1000
