"""YAML-driven Pydantic AI agent loader.

Loads declarative specs from `ara-core/src/ara/agents/*.yaml` (used by `ara`, `ara serve`,
and programmatic callers).

Launch with Ara's CLI:
    uv run ara
    uv run ara -a py -m claude:claude-sonnet-5-5
    uv run ara serve --port 8000
"""

import logging
import time
from pathlib import Path
from typing import Literal

lazy from pydantic_ai import Agent
lazy from pydantic_ai.models import Model

lazy from ara._shims.main._spec import load_agent_spec
from ara.agent_spec import (
    AGENTS_DIR,
    WorkspaceSpecBinding,
    bind_agent_spec,
    construct_agent_from_spec,
)
from ara.perf import measure_operation

logger = logging.getLogger(__name__)

__all__ = ["AGENTS_DIR", "load_agent", "load_bound_agent"]


def load_agent(
    path: Path,
    *,
    model: str | Model | None = None,
    max_tool_concurrency: int | None = None,
    binding: WorkspaceSpecBinding | None = None,
) -> Agent[None, str]:
    """Load an Agent from a YAML spec, dynamically resolving Harness capabilities."""
    with measure_operation("agent.load", logger, root_level=logging.INFO) as timing:
        started = time.monotonic() if timing is not None else 0.0
        try:
            spec = load_agent_spec(path)
        finally:
            if timing is not None:
                timing["parse_ms"] = (time.monotonic() - started) * 1000
        started = time.monotonic() if timing is not None else 0.0
        try:
            if binding is not None:
                spec = bind_agent_spec(spec, binding=binding)
            return construct_agent_from_spec(
                spec, model=model, binding=binding, max_tool_concurrency=max_tool_concurrency,
            )
        finally:
            if timing is not None:
                timing["build_ms"] = (time.monotonic() - started) * 1000


def load_bound_agent(
    path: Path,
    *,
    workspace_dir: Path,
    state_dir: Path,
    mode: Literal["code", "chat"],
    model: str | Model | None = None,
    max_tool_concurrency: int | None = None,
) -> Agent[None, str]:
    return load_agent(
        path, model=model, binding=WorkspaceSpecBinding(mode, workspace_dir, state_dir),
        max_tool_concurrency=max_tool_concurrency,
    )
