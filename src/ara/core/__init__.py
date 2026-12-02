"""`ara-core` runtime: Pydantic AI agent harness, UI-free plugins, A2UI emitters, and AG-UI 1.0 server.

Everything under `ara.core` is strictly UI-framework-free (never imports
Textual or React) and communicates with interfaces exclusively over AG-UI 1.0,
A2UI, MCP Apps, and structured status chips.
"""

from ara.core.a2ui import (
    STATUS_ACTIVITY_TYPE,
    A2UICapability,
    A2UIDeltaEvent,
    A2UISnapshotEvent,
    StatusChip,
    StatusChipsEvent,
    emit_status_chips,
    emit_surface,
    patch_surface,
)
from ara.core.plugins import (
    AraPlugin,
    CommandSpec,
    PluginContext,
    PluginLoadError,
    PluginRegistry,
    PluginSummary,
    PromptTemplate,
    ReloadResult,
    SlashCommand,
)
lazy from ara.core.session import (
    ASK_USER_EVENT_NAME,
    NOTICE_EVENT_NAME,
    AraAGUIAdapter,
    AraAGUIEventStream,
    AraRuntime,
    AskUserOption,
    AskUserPrompt,
    AskUserQuestion,
    InterruptDecision,
    build_resume_entries,
)

__all__ = [
    "ASK_USER_EVENT_NAME",
    "NOTICE_EVENT_NAME",
    "STATUS_ACTIVITY_TYPE",
    "A2UICapability",
    "A2UIDeltaEvent",
    "A2UISnapshotEvent",
    "AraAGUIAdapter",
    "AraAGUIEventStream",
    "AraPlugin",
    "AraRuntime",
    "AskUserOption",
    "AskUserPrompt",
    "AskUserQuestion",
    "CommandSpec",
    "InterruptDecision",
    "PluginContext",
    "PluginLoadError",
    "PluginRegistry",
    "PluginSummary",
    "PromptTemplate",
    "ReloadResult",
    "SlashCommand",
    "StatusChip",
    "StatusChipsEvent",
    "build_resume_entries",
    "emit_status_chips",
    "emit_surface",
    "patch_surface",
]
