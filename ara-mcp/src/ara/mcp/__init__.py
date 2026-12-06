"""Idiomatic FastMCP 4 + Pydantic AI reference MCP servers for Ara.

Servers in this package speak **pure, standard MCP 2.0 (`2026-07-28`)** with
zero Ara-specific hacks so they work identically with:
  - `fastmcp.Client` (in-process, stdio, or Streamable HTTP)
  - `pydantic_ai.mcp.MCPToolset` + `CodeMode` + `IncludeToolReturnSchemas`
  - Ara's built-in `/mcp` extension (`.mcp.json` / `~/.config/ara/mcp.json`)
  - Any third-party MCP 2.0 host (Claude Code, Cursor, etc.)

Optional client/host shims that light up bleeding-edge extensions (SEP-3415
Events push wakeups, `ctx.elicit` -> AskUser UI, MCP Skills, Resources/Prompts)
live strictly quarantined under `ara-core/src/ara/_shims/mcp/`.
"""

from __future__ import annotations

lazy from ara.mcp.kestra import KestraSettings, build_kestra_server
lazy from ara.mcp.netbox import NetBoxSettings, build_netbox_server
lazy from ara.mcp.workbench import WorkbenchSettings, build_workbench_server

__all__ = [
    "KestraSettings",
    "NetBoxSettings",
    "WorkbenchSettings",
    "build_kestra_server",
    "build_netbox_server",
    "build_workbench_server",
]
