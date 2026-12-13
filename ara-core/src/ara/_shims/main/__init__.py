"""Dispatch table for YAML capability shims used by `ara.main.load_agent`.

Each entry points to a single-purpose shim module under `ara._shims.main`.
When upstream `pydantic-ai` / `pydantic-ai-harness` adds native YAML support
for a capability, delete its module and drop its entry here.
"""

from collections.abc import Callable
from functools import cache
from typing import Any

# PEP 810 (Python 3.15): defer loading `pydantic_ai_harness` and individual shim
# modules until a YAML spec actually references them.
lazy import pydantic_ai_harness as harness
lazy from pydantic_ai.agent.spec import CapabilityNamespace
lazy from pydantic_ai.capabilities import CAPABILITY_TYPES, AbstractCapability

lazy from ara._shims.main.browser import SpecCDPBrowser
lazy from ara._shims.main.installed import installed_targets
lazy from ara._shims.main.code_mode import build_code_mode_type
lazy from ara._shims.main.compaction import SpecClearToolResults, SpecCompactionThreshold
lazy from ara._shims.main.conversation_search import build_conversation_search_type
lazy from ara._shims.main.dynamic_workflow import build_dynamic_workflow_type
lazy from ara._shims.main.fallback_compaction import build_fallback_compaction_type
lazy from ara._shims.main.memory import build_memory_type
lazy from ara._shims.main.model_spec import (
    build_advisor_type,
    build_file_understanding_type,
    build_model_fallback_type,
)
lazy from ara._shims.main.repair_tool_arguments import SpecRepairToolArguments
lazy from ara._shims.main.skills import build_skills_type
lazy from ara._shims.main.sub_agents import build_sub_agents_type

# Lambdas keep the PEP 810 `lazy from` bindings deferred until a capability is requested.
_SHIM_BUILDERS: dict[str, Callable[[], type[AbstractCapability[Any]]]] = {
    "Advisor": lambda: build_advisor_type(),
    "CDPBrowser": lambda: SpecCDPBrowser,
    "CodeMode": lambda: build_code_mode_type(),
    "CompactionThreshold": lambda: SpecCompactionThreshold,
    "ClearToolResults": lambda: SpecClearToolResults,
    "ConversationSearch": lambda: build_conversation_search_type(),
    "DynamicWorkflow": lambda: build_dynamic_workflow_type(),
    "FallbackCompaction": lambda: build_fallback_compaction_type(),
    "FileUnderstanding": lambda: build_file_understanding_type(),
    "Memory": lambda: build_memory_type(),
    "ModelFallback": lambda: build_model_fallback_type(),
    "RepairToolArguments": lambda: SpecRepairToolArguments,
    "Skills": lambda: build_skills_type(),
    "SubAgents": lambda: build_sub_agents_type(),
}


def __getattr__(name: str) -> type[AbstractCapability[Any]]:
    """Expose shim classes lazily to Pydantic AI's module:attribute resolver."""
    if builder := _SHIM_BUILDERS.get(name):
        return builder()
    raise AttributeError(name)


@cache
def _application_namespace() -> CapabilityNamespace:
    """Allow only application-owned targets. Specs cannot import arbitrary modules."""
    names = {
        name: f"pydantic_ai_harness:{name}"
        for name in harness.__all__
        if name not in CAPABILITY_TYPES
    }
    names.update({name: f"{__name__}:{name}" for name in _SHIM_BUILDERS})
    return CapabilityNamespace(names=names)


def capability_namespace() -> CapabilityNamespace:
    """Keep entry points lazy and authorize each installed target by name and distribution."""
    namespace = _application_namespace()
    additional = installed_targets(set(namespace.names) | set(CAPABILITY_TYPES))
    return CapabilityNamespace(names={**namespace.names, **additional}) if additional else namespace
