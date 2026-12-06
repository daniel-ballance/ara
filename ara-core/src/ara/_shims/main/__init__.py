"""Dispatch table for YAML capability shims used by `ara.main.load_agent`.

Each entry points to a single-purpose shim module under `ara._shims.main`.
When upstream `pydantic-ai` / `pydantic-ai-harness` adds native YAML support
for a capability, delete its module and drop its entry here.
"""

from __future__ import annotations

from collections.abc import Callable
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

# Lambdas keep the PEP 810 `lazy from` bindings deferred until a capability is requested.
_SHIM_BUILDERS: dict[str, Callable[[], type[AbstractCapability[Any]]]] = {
    "Advisor": lambda: build_advisor_type(),
    "CDPBrowser": lambda: build_cdp_browser_type(),
    "CodeMode": lambda: build_code_mode_type(),
    "CompactOnRequest": lambda: build_compact_on_request_type(),
    "ConversationSearch": lambda: build_conversation_search_type(),
    "DynamicWorkflow": lambda: build_dynamic_workflow_type(),
    "FallbackCompaction": lambda: build_fallback_compaction_type(),
    "FileUnderstanding": lambda: build_file_understanding_type(),
    "Memory": lambda: build_memory_type(),
    "ModelFallback": lambda: build_model_fallback_type(),
    "RepairToolArguments": lambda: build_repair_tool_arguments_type(),
    "Skills": lambda: build_skills_type(),
    "SubAgents": lambda: build_sub_agents_type(),
}


def has_capability_shim(name: str) -> bool:
    """Return True if Ara provides a YAML-spec shim for `name` (including core overrides)."""
    return name in _SHIM_BUILDERS


def resolve_capability_type(name: str) -> type[AbstractCapability[Any]] | None:
    """Resolve a YAML capability name via Ara shims or `pydantic_ai_harness`."""
    builder = _SHIM_BUILDERS.get(name)
    if builder is not None:
        return builder()
    cls = getattr(harness, name, None)
    if isinstance(cls, type) and issubclass(cls, AbstractCapability):
        return cls
    return None
