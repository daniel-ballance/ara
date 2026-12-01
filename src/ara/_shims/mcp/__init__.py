"""Quarantined MCP 2.0 extension shims bridging FastMCP 4 to Pydantic AI & Pax.

One module per upstream gap so each can be audited via `rg "SHIM\\(" src/` and
deleted (`git rm`) cleanly when upstream `pydantic-ai`, `pydantic-ai-harness`,
or `pydantic-ai-pax` ships native support:

- `events.py`            — SEP-3415 `EventsExtension` push subscriber + zero-poll
                           `MCPTaskEventBridge` (`fire_and_wake` and `wait` modes)
- `elicitation.py`       — `ctx.elicit()` -> Harness/Pax `AskUser` answerer bridge
- `skills.py`            — `io.modelcontextprotocol/skills` -> deferred capability
- `resources_prompts.py` — MCP resources & prompts -> `read_only` tools for `CodeMode`
- `plugin.py`            — `AraMCPExtensionsPlugin` wiring all four into Pax
"""

from __future__ import annotations

lazy from ara._shims.mcp.elicitation import make_ask_user_elicitation_handler
lazy from ara._shims.mcp.events import (
    MCPEventSubscriber,
    MCPTaskEventBridge,
    PendingMCPTask,
)
lazy from ara._shims.mcp.plugin import (
    AraMCPExtensionsPlugin,
    MCPExtensionServerConfig,
    MCPExtensionsPluginSettings,
)
lazy from ara._shims.mcp.resources_prompts import MCPResourcesAndPromptsCapability
lazy from ara._shims.mcp.skills import MCPSkillsCapability

__all__ = [
    "AraMCPExtensionsPlugin",
    "MCPEventSubscriber",
    "MCPExtensionServerConfig",
    "MCPExtensionsPluginSettings",
    "MCPResourcesAndPromptsCapability",
    "MCPSkillsCapability",
    "MCPTaskEventBridge",
    "PendingMCPTask",
    "make_ask_user_elicitation_handler",
]
