"""Dispatch table for YAML capability shims used by `ara.main.load_agent`.

Each entry in `_SHIM_BUILDERS` points to a single-purpose shim module under
`ara._shims.main`. When upstream `pydantic-ai-harness` adds native YAML support
for a capability, delete its module and drop its entry here.
"""

from typing import Any

# PEP 810 (Python 3.15): defer loading `pydantic_ai_harness` and individual shim
# modules until a YAML spec actually references them.
lazy import pydantic_ai_harness as harness
from pydantic_ai.capabilities import AbstractCapability

lazy from ara._shims.main.fallback_compaction import build_fallback_compaction_type
lazy from ara._shims.main.repair_tool_arguments import build_repair_tool_arguments_type
lazy from ara._shims.main.skills import build_skills_type
lazy from ara._shims.main.sub_agents import build_sub_agents_type


def _build_shim(name: str) -> type[AbstractCapability[Any]] | None:
    match name:
        case "FallbackCompaction":
            return build_fallback_compaction_type()
        case "Skills":
            return build_skills_type()
        case "RepairToolArguments":
            return build_repair_tool_arguments_type()
        case "SubAgents":
            return build_sub_agents_type()
        case _:
            return None


def resolve_capability_type(name: str) -> type[AbstractCapability[Any]] | None:
    """Resolve a non-core YAML capability name via Ara shims or `pydantic_ai_harness`."""
    shimmed = _build_shim(name)
    if shimmed is not None:
        return shimmed
    cls = getattr(harness, name, None)
    if isinstance(cls, type) and issubclass(cls, AbstractCapability):
        return cls
    return None
