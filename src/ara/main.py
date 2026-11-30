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

from dataclasses import dataclass
from pathlib import Path
from typing import Any

# PEP 810 (Python 3.15): defer loading `pydantic_ai_harness` until a YAML spec
# actually references a non-core capability. Harness itself uses module-level
# `__getattr__`, so only the specific capability submodules named in YAML load.
lazy import pydantic_ai_harness as harness
from pydantic_ai import Agent
from pydantic_ai.agent.spec import AgentSpec, CapabilitySpec
from pydantic_ai.capabilities import CAPABILITY_TYPES, AbstractCapability
from pydantic_ai.models import Model, ModelResolutionContext
from pydantic_ai.settings import ModelSettings

from ara.providers import is_ara_model, resolve_model
from ara.settings import get_settings


@dataclass
class _AraModelResolver(AbstractCapability[Any]):
    """Resolve Ara custom provider prefixes (`chatgpt:`, `x:`, `claude:`, `google-ai:`).

    Attached to `SubAgents.shared_capabilities` so delegated sub-agents can pick
    Ara-prefixed models from the YAML `models:` menu in interactive Pax, remote
    web, headless `-p`, and standalone runs alike.
    """

    async def resolve_model_id(
        self,
        ctx: ModelResolutionContext[Any],
        *,
        model_id: str,
    ) -> Model | None:
        del ctx
        if is_ara_model(model_id):
            return resolve_model(model_id)
        return None


def _fallback_compaction_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable adapter for `FallbackCompaction` on demand.

    In `pydantic_ai_harness`, `FallbackCompaction` is Python-only because its
    `fallback_chain` expects live strategy instances rather than raw YAML dicts.
    Wrapping it in a factory defers importing `pydantic_ai_harness.compaction`
    unless the YAML actually uses `FallbackCompaction`.
    """

    # `Agent.from_spec` validates that every custom capability class is a dataclass.
    @dataclass
    class _SpecFallbackCompaction(harness.FallbackCompaction):
        @classmethod
        def get_serialization_name(cls) -> str:
            # Register under the original YAML name so the spec stays standard.
            return "FallbackCompaction"

        @classmethod
        def from_spec(
            cls, *, fallback_chain: list[Any], **kwargs: Any
        ) -> harness.FallbackCompaction:
            # Recursively convert each nested YAML entry (e.g. SummarizingCompaction,
            # SlidingWindowCompaction) into a real Harness strategy instance.
            strategies = []
            for item in fallback_chain:
                cs = CapabilitySpec.model_validate(item)
                sub_cls = getattr(harness, cs.name)
                args = cs.arguments
                if isinstance(args, dict):
                    strategies.append(sub_cls.from_spec(**args))
                elif args is None:
                    strategies.append(sub_cls.from_spec())
                else:
                    strategies.append(sub_cls.from_spec(args))
            return harness.FallbackCompaction(fallback_chain=strategies, **kwargs)

    return _SpecFallbackCompaction


def _skills_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable adapter for `Skills` that expands `~` in directories.

    `pydantic_ai_harness.Skills` intentionally leaves `~` unexpanded because a
    workspace may be a remote sandbox with its own home directory. For local
    YAML specs referencing `~/.ara/skills` or `~/.pax/skills`, expand leading
    `~` against the host home directory before delegating to `Skills.from_spec`.
    """

    @dataclass(init=False)
    class _SpecSkills(harness.Skills):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "Skills"

        @classmethod
        def from_spec(
            cls, *, directories: str | Path | list[str | Path], **kwargs: Any
        ) -> harness.Skills:
            if isinstance(directories, (str, Path)):
                expanded: str | Path | list[str] = str(Path(directories).expanduser())
            else:
                expanded = [str(Path(d).expanduser()) for d in directories]
            return harness.Skills(directories=expanded, **kwargs)

    return _SpecSkills


def _repair_tool_arguments_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable adapter for `RepairToolArguments` on demand.

    Harness's own `Coder` bundles `RepairToolArguments` to heal malformed JSON
    tool-call arguments with `json-repair` before schema validation, but the
    class is not re-exported at top-level `pydantic_ai_harness` and is not a
    `@dataclass` (which `Agent.from_spec` requires for custom capability types).
    """
    from pydantic_ai_harness.repair_tool_arguments import RepairToolArguments

    @dataclass(init=False)
    class _SpecRepairToolArguments(RepairToolArguments):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "RepairToolArguments"

        @classmethod
        def from_spec(cls, **kwargs: Any) -> RepairToolArguments:
            return RepairToolArguments(**kwargs)

    return _SpecRepairToolArguments


def _sub_agents_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable adapter for `SubAgents` with `ModelOption` & Ara model resolution.

    In YAML, entries under `SubAgents.models` may be either bare model strings
    (`"chatgpt:gpt-6.1-terra"`) or dicts (`{model, description?, settings?}`)
    that convert into `ModelOption(..., settings=ModelSettings(...))`. Also
    injects `_AraModelResolver()` into `shared_capabilities` so sub-agents can
    resolve Ara's custom provider prefixes (`chatgpt:`, `x:`, `claude:`, `google-ai:`).
    """
    from pydantic_ai_harness.sub_agents import ModelOption, SubAgents

    @dataclass(init=False)
    class _SpecSubAgents(SubAgents):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "SubAgents"

        @classmethod
        def from_spec(
            cls,
            *,
            models: dict[str, Any] | None = None,
            shared_capabilities: list[Any] | None = None,
            **kwargs: Any,
        ) -> SubAgents:
            parsed_models: dict[str, str | ModelOption] = {}
            for key, value in (models or {}).items():
                if isinstance(value, dict):
                    raw_settings = value.get("settings")
                    model_settings = (
                        ModelSettings(**raw_settings)
                        if isinstance(raw_settings, dict)
                        else None
                    )
                    parsed_models[key] = ModelOption(
                        value["model"],
                        description=value.get("description"),
                        settings=model_settings,
                    )
                else:
                    parsed_models[key] = value

            shared = list(shared_capabilities or ())
            if not any(isinstance(cap, _AraModelResolver) for cap in shared):
                shared.append(_AraModelResolver())

            return SubAgents(
                models=parsed_models,
                shared_capabilities=shared,
                **kwargs,
            )

    return _SpecSubAgents


def load_agent(
    path: Path,
    *,
    model: str | Model | None = None,
    refine_output: bool = False,
) -> Agent[None, str]:
    """Load an Agent from a YAML spec, dynamically resolving Harness capabilities.

    Pydantic AI's spec loader only auto-registers core capabilities
    (`CAPABILITY_TYPES`). Inspecting `spec.capabilities` first lets us pass only
    the Harness classes referenced in YAML—avoiding manual imports, unused
    optional extras, and deprecation warnings.

    Also resolves Ara's custom provider prefixes (`chatgpt:`, `x:`, `claude:`,
    `google-ai:`) when set in `spec.model`, passed via `model=`, or set in
    `ARA_MODEL`, and optionally appends `RefineOutput` when `refine_output=True`.
    """
    spec = AgentSpec.from_file(path)
    custom: list[type[AbstractCapability[Any]]] = []
    seen: set[str] = set()

    for cap in spec.capabilities:
        # Core capabilities (e.g. Caching, SetToolMetadata, ToolSearch) are
        # already registered by Pydantic AI; skip them and avoid duplicates.
        if cap.name in CAPABILITY_TYPES or cap.name in seen:
            continue
        if cap.name == "FallbackCompaction":
            cls: Any = _fallback_compaction_type()
        elif cap.name == "Skills":
            cls = _skills_type()
        elif cap.name == "RepairToolArguments":
            cls = _repair_tool_arguments_type()
        elif cap.name == "SubAgents":
            cls = _sub_agents_type()
        else:
            cls = getattr(harness, cap.name, None)
        if isinstance(cls, type) and issubclass(cls, AbstractCapability):
            custom.append(cls)
            seen.add(cap.name)

    # Resolve Ara custom provider strings (`x:grok-4.7`, etc.) into concrete
    # `Model` instances before `Agent.from_spec`, since core Pydantic AI only
    # knows its built-in provider prefixes.
    requested_model: str | Model | None = model if model is not None else spec.model
    resolved_model: str | Model | None = (
        resolve_model(requested_model)
        if isinstance(requested_model, str) and is_ara_model(requested_model)
        else requested_model
    )

    if refine_output and "RefineOutput" not in seen:
        spec = spec.model_copy(
            update={"capabilities": [*spec.capabilities, CapabilitySpec.model_validate("RefineOutput")]}
        )
        custom.append(harness.RefineOutput)

    return Agent.from_spec(spec, custom_capability_types=custom, model=resolved_model)


AGENTS_DIR = Path(__file__).parent / "agents"

_settings = get_settings()

# Resolve relative to `__file__` (not cwd) so `pax --agent` works from any directory.
# `ARA_AGENT` lets `ara -a <name>` select another YAML spec in `AGENTS_DIR` while
# defaulting to `ara.yaml` when invoked directly as `pax --agent ara.main:agent`.
# `ARA_MODEL` lets headless `ara -p ... -m x:...` inject an Ara provider model.
# `ARA_REFINE_OUTPUT` lets `ara --refineoutput` enable a self-review round on output.
# Note: Pax attaches a `LocalWorkspace` for the launch directory automatically.
# Outside Pax, pass `capabilities=[LocalWorkspace(".")]` when running `agent`.
agent = load_agent(
    AGENTS_DIR / f"{_settings.agent}.yaml",
    model=_settings.model,
    refine_output=_settings.refine_output,
)
