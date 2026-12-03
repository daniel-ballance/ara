"""Shared YAML `AgentSpec` -> `Agent` builder used by `ara.main` and `dynamic_workflow`.

Keeps capability shim resolution and `AraModelResolver` attachment in one place
so `_shims/main/` modules never need circular back-imports into `ara.main`.
"""

from __future__ import annotations

from contextvars import ContextVar
import logging
import time
from pathlib import Path
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.agent.spec import AgentSpec
from pydantic_ai.capabilities import CAPABILITY_TYPES, AbstractCapability
from pydantic_ai.exceptions import UserError
from pydantic_ai.models import Model

from ara._shims.main import has_capability_shim, resolve_capability_type
from ara._shims.main._models import AraModelResolver
from ara.perf import measure_operation
from ara.providers import is_ara_model, resolve_model

AGENTS_DIR = Path(__file__).parents[2] / "agents"
_SPEC_READ_ONLY_VAR: ContextVar[bool] = ContextVar("_ara_spec_read_only", default=False)

logger = logging.getLogger(__name__)


def load_agent_spec(path: Path) -> AgentSpec:
    """Parse an `AgentSpec` file, preferring PyYAML's C `CSafeLoader` when available.

    SHIM(pydantic-ai): `AgentSpec.from_text()` calls pure-Python `yaml.safe_load()`
    even when `libyaml` (`yaml.CSafeLoader`) is installed (~12x faster on `ara.yaml`).
    Remove when: `pydantic_ai.agent.spec` uses `yaml.CSafeLoader` when available.
    """
    if path.suffix.lower() in {".yaml", ".yml"}:
        import yaml

        c_loader = getattr(yaml, "CSafeLoader", None)
        if c_loader is not None:
            content = path.read_text(encoding="utf-8").removeprefix("\ufeff")
            data = yaml.load(content, Loader=c_loader)
            if not isinstance(data, dict) or not all(isinstance(k, str) for k in data):
                raise UserError(f"Agent spec must parse to an object, got {type(data).__name__}")
            return AgentSpec.from_dict(data)
    return AgentSpec.from_file(path)


def _spec_is_hard_read_only(spec: AgentSpec) -> bool:
    """Return True when `spec` declares read-only `FileSystem` and omits `Shell`."""
    has_ro_fs = False
    for cap in spec.capabilities:
        if cap.name == "Shell":
            return False
        if cap.name == "FileSystem":
            args = cap.arguments if isinstance(cap.arguments, dict) else {}
            if not args.get("read_only", False):
                return False
            tools = set(args.get("tools") or ())
            if tools & {"write_file", "edit_file", "create_directory"}:
                return False
            has_ro_fs = True
    return has_ro_fs


def build_agent_from_spec(
    spec: AgentSpec,
    *,
    model: str | Model | None = None,
) -> Agent[None, str]:
    """Construct an Agent from an already validated spec."""
    with measure_operation("agent.load", logger, root_level=logging.INFO) as timing:
        started = time.monotonic() if timing is not None else 0.0
        try:
            return _build_agent_from_spec(spec, model=model)
        finally:
            if timing is not None:
                timing["build_ms"] = (time.monotonic() - started) * 1000


def _build_agent_from_spec(
    spec: AgentSpec,
    *,
    model: str | Model | None = None,
) -> Agent[None, str]:
    """Construct an `Agent` from a validated `AgentSpec`, resolving Harness & Ara shims."""
    custom: list[type[AbstractCapability[Any]]] = []
    seen: set[str] = set()

    for cap in spec.capabilities:
        if cap.name in seen:
            continue
        # Core capabilities (e.g. Caching, SetToolMetadata, ToolSearch) are
        # already registered by Pydantic AI unless Ara explicitly shims them.
        if cap.name in CAPABILITY_TYPES and not has_capability_shim(cap.name):
            continue
        cls = resolve_capability_type(cap.name)
        if cls is not None:
            custom.append(cls)
            seen.add(cap.name)

    # SHIM(pydantic-ai): Pre-resolve Ara custom provider strings (`x:grok-4.7`, etc.)
    # before `Agent.from_spec`, since core Pydantic AI only knows built-in prefixes.
    # Remove when: `pydantic_ai` supports global/entrypoint custom provider registration.
    requested_model: str | Model | None = model if model is not None else spec.model
    resolved_model: str | Model | None = (
        resolve_model(requested_model)
        if isinstance(requested_model, str) and is_ara_model(requested_model)
        else requested_model
    )

    ro_tok = _SPEC_READ_ONLY_VAR.set(_spec_is_hard_read_only(spec))
    try:
        return Agent.from_spec(
            spec,
            custom_capability_types=custom,
            model=resolved_model,
            capabilities=[AraModelResolver()],
        )
    finally:
        _SPEC_READ_ONLY_VAR.reset(ro_tok)
