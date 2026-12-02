"""Dispatch table for YAML capability shims used by `ara.main.load_agent`.

Each entry points to a single-purpose shim module under `ara._shims.main`.
When upstream `pydantic-ai` / `pydantic-ai-harness` adds native YAML support
for a capability, delete its module and drop its entry here.
"""

from typing import Any

# PEP 810 (Python 3.15): defer loading `pydantic_ai_harness` and individual shim
# modules until a YAML spec actually references them.
lazy import pydantic_ai_harness as harness
from pydantic_ai.capabilities import AbstractCapability

lazy from ara._shims.main.cdp_browser import build_cdp_browser_type
lazy from ara._shims.main.code_mode import build_code_mode_type
lazy from ara._shims.main.compact_on_request import build_compact_on_request_type
lazy from ara._shims.main.conversation_search import build_conversation_search_type
lazy from ara._shims.main.dynamic_workflow import build_dynamic_workflow_type
lazy from ara._shims.main.fallback_compaction import build_fallback_compaction_type
lazy from ara._shims.main.memory import build_memory_type
lazy from ara._shims.main.model_spec import (
    build_advisor_type,
    build_file_understanding_type,
    build_model_fallback_type,
)
lazy from ara._shims.main.repair_tool_arguments import build_repair_tool_arguments_type
lazy from ara._shims.main.skills import build_skills_type
lazy from ara._shims.main.sub_agents import build_sub_agents_type

_SHIMMED_NAMES = frozenset(
    {
        "Advisor",
        "CDPBrowser",
        "CodeMode",
        "CompactOnRequest",
        "ConversationSearch",
        "DynamicWorkflow",
        "FallbackCompaction",
        "FileUnderstanding",
        "Memory",
        "ModelFallback",
        "RepairToolArguments",
        "Skills",
        "SubAgents",
    }
)


def has_capability_shim(name: str) -> bool:
    """Return True if Ara provides a YAML-spec shim for `name` (including core overrides)."""
    return name in _SHIMMED_NAMES


def _build_shim(name: str) -> type[AbstractCapability[Any]] | None:
    match name:
        case "Advisor":
            return build_advisor_type()
        case "CDPBrowser":
            return build_cdp_browser_type()
        case "CodeMode":
            return build_code_mode_type()
        case "CompactOnRequest":
            return build_compact_on_request_type()
        case "ConversationSearch":
            return build_conversation_search_type()
        case "DynamicWorkflow":
            return build_dynamic_workflow_type()
        case "FallbackCompaction":
            return build_fallback_compaction_type()
        case "FileUnderstanding":
            return build_file_understanding_type()
        case "Memory":
            return build_memory_type()
        case "ModelFallback":
            return build_model_fallback_type()
        case "RepairToolArguments":
            return build_repair_tool_arguments_type()
        case "Skills":
            return build_skills_type()
        case "SubAgents":
            return build_sub_agents_type()
        case _:
            return None


def resolve_capability_type(name: str) -> type[AbstractCapability[Any]] | None:
    """Resolve a YAML capability name via Ara shims or `pydantic_ai_harness`."""
    shimmed = _build_shim(name)
    if shimmed is not None:
        return shimmed
    cls = getattr(harness, name, None)
    if isinstance(cls, type) and issubclass(cls, AbstractCapability):
        return cls
    return None
