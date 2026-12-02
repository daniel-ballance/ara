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
    WAKEUP_EVENT_NAME,
    AraAGUIAdapter,
    AraAGUIEventStream,
    AraRuntime,
    AskUserOption,
    AskUserPrompt,
    AskUserQuestion,
    InterruptDecision,
    ModelChoice,
    build_resume_entries,
    discover_available_models,
)
lazy from ara.core.sessions import (
    SessionStore,
    SessionSummary,
    messages_to_agui_snapshot,
)
lazy from ara.core.mcp_plugin import (
    AraMCPPlugin,
    MCPServerConfig,
    load_mcp_server_configs,
)

__all__ = [
    "ASK_USER_EVENT_NAME",
    "NOTICE_EVENT_NAME",
    "WAKEUP_EVENT_NAME",
    "STATUS_ACTIVITY_TYPE",
    "A2UICapability",
    "A2UIDeltaEvent",
    "A2UISnapshotEvent",
    "AraAGUIAdapter",
    "AraAGUIEventStream",
    "AraMCPPlugin",
    "AraPlugin",
    "AraRuntime",
    "AskUserOption",
    "AskUserPrompt",
    "AskUserQuestion",
    "CommandSpec",
    "InterruptDecision",
    "MCPServerConfig",
    "ModelChoice",
    "PluginContext",
    "PluginLoadError",
    "PluginRegistry",
    "PluginSummary",
    "PromptTemplate",
    "ReloadResult",
    "SessionStore",
    "SessionSummary",
    "SlashCommand",
    "StatusChip",
    "StatusChipsEvent",
    "build_resume_entries",
    "discover_available_models",
    "emit_status_chips",
    "emit_surface",
    "load_mcp_server_configs",
    "messages_to_agui_snapshot",
    "patch_surface",
]
