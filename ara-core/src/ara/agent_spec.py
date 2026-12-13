"""Ara domain logic for binding and constructing `Agent` instances from YAML `AgentSpec`s.

Keeps workspace-binding rules, hard-read-only detection, and capability assembly
separate from the quarantined upstream shims in `ara._shims.main._spec`.
"""

import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import PositiveInt, StringConstraints, TypeAdapter
from pydantic_settings import BaseSettings, SettingsConfigDict

lazy from pydantic_ai import Agent
lazy from pydantic_ai.agent.spec import AgentSpec, CapabilitySpec
lazy from pydantic_ai.models import Model

lazy from ara._shims.main import capability_namespace
lazy from ara._shims.main._models import AraModelResolver
lazy from ara._shims.main._spec import load_agent_spec, resolve_spec_model
from ara.perf import measure_operation

AGENTS_DIR = Path(__file__).parent / "agents"

_SPEC_READ_ONLY_VAR: ContextVar[bool] = ContextVar("_ara_spec_read_only", default=False)

logger = logging.getLogger(__name__)


class _AgentLimits(BaseSettings):
    """Per-run limits for agents assembled from YAML or a validated spec."""

    model_config = SettingsConfigDict(env_prefix="ARA_", strict=True)
    max_tool_concurrency: PositiveInt | None = None


@dataclass(frozen=True, slots=True)
class WorkspaceSpecBinding:
    mode: Literal["code", "chat"]
    workspace_dir: Path
    state_dir: Path
    step_max_snapshots_per_run: int = 16

    @property
    def upload_dirs(self) -> tuple[Path, Path]:
        return self.workspace_dir.resolve() / "uploads", self.state_dir.resolve() / "uploads"


_ACTIVE_SPEC_BINDING_VAR: ContextVar[WorkspaceSpecBinding | None] = ContextVar(
    "_ara_workspace_spec_binding", default=None
)


def _unwrap_prefix(cap: CapabilitySpec) -> CapabilitySpec:
    if cap.name == "PrefixTools" and "capability" in cap.kwargs:
        return _unwrap_prefix(CapabilitySpec.model_validate(cap.kwargs["capability"]))
    return cap


def spec_is_hard_read_only(spec: AgentSpec) -> bool:
    """Return True when `spec` declares read-only `FileSystem` and omits `Shell`."""
    has_ro_fs = False
    for entry in spec.capabilities:
        cap = _unwrap_prefix(entry)
        if cap.name == "Shell":
            return False
        if cap.name == "FileSystem":
            args = cap.kwargs
            if not args.get("read_only", False):
                return False
            tools = set(args.get("tools") or ())
            if tools & {"write_file", "edit_file", "create_directory"}:
                return False
            has_ro_fs = True
    return has_ro_fs


def active_spec_binding() -> WorkspaceSpecBinding | None:
    """Workspace scope while constructing the current spec."""
    return _ACTIVE_SPEC_BINDING_VAR.get()


def active_spec_read_only() -> bool:
    """Read-only policy while constructing the current spec."""
    return _SPEC_READ_ONLY_VAR.get()


def build_agent_from_spec(
    spec: AgentSpec,
    *,
    model: str | Model | None = None,
    max_tool_concurrency: int | None = None,
) -> Agent[None, str]:
    """Construct an Agent from an already validated spec."""
    with measure_operation("agent.load", logger, root_level=logging.INFO) as timing:
        started = time.monotonic() if timing is not None else 0.0
        try:
            return construct_agent_from_spec(spec, model=model, max_tool_concurrency=max_tool_concurrency)
        finally:
            if timing is not None:
                timing["build_ms"] = (time.monotonic() - started) * 1000


def construct_agent_from_spec(
    spec: AgentSpec,
    *,
    model: str | Model | None = None,
    max_tool_concurrency: int | None = None,
    binding: WorkspaceSpecBinding | None = None,
) -> Agent[None, str]:
    """Construct an `Agent` from a validated `AgentSpec`, resolving Harness & Ara shims."""
    if max_tool_concurrency is None:
        max_tool_concurrency = (spec.metadata or {}).get("max_tool_concurrency")
    limits = (
        _AgentLimits() if max_tool_concurrency is None
        else _AgentLimits(max_tool_concurrency=max_tool_concurrency)
    )
    # Leave native provider mappings to Agent.from_spec, which owns provider validation.
    if model is None and isinstance(spec.model, str):
        model = spec.model
    resolved_model = resolve_spec_model(model)

    with _ACTIVE_SPEC_BINDING_VAR.set(binding), _SPEC_READ_ONLY_VAR.set(spec_is_hard_read_only(spec)):
        return Agent.from_spec(
            spec,
            capability_namespace=capability_namespace(),
            max_tool_concurrency=limits.max_tool_concurrency,
            model=resolved_model,
            capabilities=[AraModelResolver()],
        )


def bind_agent_spec(spec: AgentSpec, *, binding: WorkspaceSpecBinding) -> AgentSpec:
    """Bind declared capabilities to the effective workspace without mutating the spec."""
    capabilities = [_bind_capability(cap, binding) for cap in spec.capabilities]
    return spec.model_copy(update={"capabilities": capabilities})


_PROFILE_NAME = TypeAdapter(Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,47}$")])


def _browser_profile(binding: WorkspaceSpecBinding, name: str) -> str:
    # Worktrees and chat threads may share state. Scope browser credentials to a workspace.
    profile = _PROFILE_NAME.validate_python(name)
    workspace = sha256(str(binding.workspace_dir.resolve()).encode()).hexdigest()
    path = binding.state_dir.resolve() / "browser-profiles" / workspace / profile
    if path.resolve() != path:
        raise ValueError("CDPBrowser.profile cannot use symlinks")
    return str(path)


_STATE_DATABASES = {
    "Memory": "memory.db",
    "Planning": "plan.db",
    "StepPersistence": "steps.db",
    "ConversationSearch": "steps.db",
}


def _bind_capability(cap: CapabilitySpec, binding: WorkspaceSpecBinding) -> CapabilitySpec:
    args = cap.kwargs.copy()
    if cap.name == "PrefixTools" and "capability" in args:
        nested = CapabilitySpec.model_validate(args["capability"])
        args["capability"] = _bind_capability(nested, binding).model_dump(context={"use_short_form": True})
    elif cap.name == "BedrockAgentCoreSandbox":
        # The runtime passes an explicit local backend, which wins over workspace capabilities.
        raise ValueError("BedrockAgentCoreSandbox conflicts with Ara's local workspace. Use an unbound agent.")
    elif cap.name == "CDPBrowser" and "profile" in args:
        if "user_data_dir" in args:
            raise ValueError("Choose CDPBrowser.profile or user_data_dir")
        args["user_data_dir"] = _browser_profile(binding, args.pop("profile"))
    elif cap.name in _STATE_DATABASES:
        database = args.get("database")
        backend = args.get("backend")
        relative_database = database is None or not Path(database).expanduser().is_absolute()
        bind_sqlite = backend in (None, "sqlite") and relative_database
        if bind_sqlite:
            args["backend"] = "sqlite"
            args["database"] = str(binding.state_dir / _STATE_DATABASES[cap.name])
            if cap.name == "StepPersistence":
                args["capture_frontier"] = True
                args["max_snapshots_per_run"] = (
                    args.get("max_snapshots_per_run") or binding.step_max_snapshots_per_run
                )
    elif binding.mode == "chat" and cap.name == "FileSystem" and not args.get("read_only"):
        _protect_uploads(args, binding)
    elif binding.mode == "chat" and cap.name == "RepoContext":
        args["walk_up"] = None
        args.pop("home_dir", None)
    elif cap.name == "DynamicWorkflow" and "agents" in args:
        args["agents"] = [_bind_workflow_entry(entry, binding) for entry in args["agents"]]
    else:
        return cap
    return cap.model_copy(update={"arguments": args}) if args else cap


def _protect_uploads(args: dict[str, Any], binding: WorkspaceSpecBinding) -> None:
    from pydantic_ai_harness.file_system import FileSystem

    # Preserve Harness's own error if both aliases are specified; otherwise carry defaults.
    if "protected_patterns" in args and "read_only_patterns" not in args:
        defaults = args.pop("protected_patterns")
    else:
        defaults = FileSystem().read_only_patterns
    patterns = list(args.get("read_only_patterns", defaults))
    root_setting = args.get("root_dir")
    if root_setting is None:
        patterns.extend(("uploads", "uploads/**"))
    else:
        root = (binding.workspace_dir / root_setting).resolve()
        for upload_dir in binding.upload_dirs:
            if upload_dir.is_relative_to(root):
                relative = upload_dir.relative_to(root).as_posix()
                patterns.extend((relative, f"{relative}/**"))
    args["read_only_patterns"] = list(dict.fromkeys(patterns))


def _bind_workflow_entry(entry: dict[str, Any], binding: WorkspaceSpecBinding) -> dict[str, Any]:
    inline = entry.get("capabilities")
    if inline is None:
        return entry
    nested = bind_agent_spec(AgentSpec(capabilities=inline), binding=binding)
    # Use AgentSpec's own wire format so positional and keyword arguments stay distinct.
    return {
        **entry,
        "capabilities": [cap.model_dump(context={"use_short_form": True}) for cap in nested.capabilities],
    }


__all__ = [
    "AGENTS_DIR",
    "WorkspaceSpecBinding",
    "active_spec_binding",
    "active_spec_read_only",
    "bind_agent_spec",
    "build_agent_from_spec",
    "construct_agent_from_spec",
    "load_agent_spec",
    "spec_is_hard_read_only",
]
