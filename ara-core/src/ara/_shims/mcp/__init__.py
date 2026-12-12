"""Quarantined MCP 2.0 extension shims bridging FastMCP 4 to Pydantic AI & Harness.

One module per upstream gap so each can be audited via `rg "SHIM\\(" src/` and
deleted (`git rm`) cleanly when upstream `pydantic-ai` or `pydantic-ai-harness`
ships native support:

- `events.py`            — SEP-3415 `EventsExtension` push subscriber + zero-poll
                           `MCPTaskEventBridge` (`fire_and_wake` and `wait` modes)
- `elicitation.py`       — `ctx.elicit()` -> Harness `AskUser` answerer bridge
- `skills.py`            — `io.modelcontextprotocol/skills` -> deferred capability
- `resources_prompts.py` — MCP resources & prompts -> `read_only` tools for `CodeMode`
"""

from __future__ import annotations

from typing import Any

lazy from pydantic_ai.tools import ToolAnnotations
lazy from pydantic_ai.toolsets import FunctionToolset

lazy from ara._shims.mcp.elicitation import make_ask_user_elicitation_handler
lazy from ara._shims.mcp.events import (
    MCPEventSubscriber,
    MCPTaskEventBridge,
    PendingMCPTask,
)
lazy from ara._shims.mcp.resources_prompts import MCPResourcesAndPromptsCapability
lazy from ara._shims.mcp.skills import MCPSkillsCapability


def read_only_tool(toolset: FunctionToolset[Any]):
    """Annotate Ara-owned tools. Harness CodeMode still reads the metadata flag for speculation."""
    annotations = ToolAnnotations(read_only=True)
    return toolset.tool_plain(annotations=annotations, metadata={"read_only": annotations.read_only})


def _extract_mcp_text(block: Any, *, fallback_str: bool = True) -> str | None:
    """Decode one FastMCP resource/prompt content block to UTF-8 text."""
    if isinstance(block, str):
        return block
    text = getattr(block, "text", None)
    if isinstance(text, str):
        return text
    blob = getattr(block, "blob", None)
    if isinstance(blob, (bytes, bytearray)):
        return blob.decode("utf-8", errors="replace")
    return str(block) if fallback_str else None


__all__ = [
    "MCPEventSubscriber",
    "MCPResourcesAndPromptsCapability",
    "MCPSkillsCapability",
    "MCPTaskEventBridge",
    "PendingMCPTask",
    "_extract_mcp_text",
    "make_ask_user_elicitation_handler",
]
