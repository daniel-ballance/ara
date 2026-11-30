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
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.agent.spec import AgentSpec, CapabilitySpec
from pydantic_ai.capabilities import CAPABILITY_TYPES, AbstractCapability
from pydantic_ai.models import Model

from ara._shims.main import has_capability_shim, resolve_capability_type
from ara._shims.main.sub_agents import AraModelResolver
from ara.providers import is_ara_model, resolve_model
from ara.settings import get_settings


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
        if cap.name in seen:
            continue
        # Core capabilities (e.g. Caching, SetToolMetadata, ToolSearch) are
        # already registered by Pydantic AI unless Ara explicitly shims them
        # (e.g. ModelFallback / FileUnderstanding for custom Ara prefixes).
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

    if refine_output and "RefineOutput" not in seen:
        refine_cls = resolve_capability_type("RefineOutput")
        if refine_cls is not None:
            spec = spec.model_copy(
                update={
                    "capabilities": [
                        *spec.capabilities,
                        CapabilitySpec.model_validate("RefineOutput"),
                    ]
                }
            )
            custom.append(refine_cls)

    return Agent.from_spec(
        spec,
        custom_capability_types=custom,
        model=resolved_model,
        capabilities=[AraModelResolver()],
    )


AGENTS_DIR = Path(__file__).parent / "agents"

_settings = get_settings()

# SHIM(pydantic-ai-pax): Pax loads custom agents by importing `ara.main:agent`, so
# CLI flags (`-a`, `--refineoutput`, and headless `-m <ara-provider>`) are passed
# across the import boundary via `ARA_AGENT`, `ARA_REFINE_OUTPUT`, and `ARA_MODEL`.
# Remove when: `pax --agent` supports passing agent factory kwargs or plugins.
# Note: Pax attaches a `LocalWorkspace` for the launch directory automatically.
# Outside Pax, pass `capabilities=[LocalWorkspace(".")]` when running `agent`.
agent = load_agent(
    AGENTS_DIR / f"{_settings.agent}.yaml",
    model=_settings.model,
    refine_output=_settings.refine_output,
)
