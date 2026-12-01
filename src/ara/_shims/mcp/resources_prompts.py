"""SHIM(pydantic-ai-pax): Surface MCP Resources & Prompts as `read_only` agent tools.

Why this shim exists:
  `pydantic_ai.mcp.MCPToolset` implements `list_resources()`, `read_resource()`,
  `list_prompts()`, and `get_prompt()`, and FastMCP 4 serves them natively, but
  Pax's built-in `MCPPlugin` only exposes MCP *tools* to the agent loop.

What this shim provides:
  `MCPResourcesAndPromptsCapability` exposes four typed, `read_only=True` tools
  over a connected `fastmcp.Client`:
    - `list_mcp_resources()` (concrete resources + URI templates)
    - `read_mcp_resource(uri)` (reads concrete or templated `workbench://...` URIs)
    - `list_mcp_prompts()`
    - `get_mcp_prompt(name, arguments=None)`

  Every tool returns a Pydantic `BaseModel` (for `IncludeToolReturnSchemas`)
  and sets `metadata={"read_only": True}` so `CodeMode(speculate: declared)`
  folds and speculates on them automatically.

Remove when:
  `pydantic_ai_pax.mcp` exposes MCP resources and prompts directly to the agent
  and Pax's slash-command menu.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset

try:
    from fastmcp import Client
except ImportError as exc:  # pragma: no cover - guarded optional extra
    raise ImportError(
        "MCP Resources/Prompts shim requires the `mcp` extra (`fastmcp>=4.0.0`). "
        "Install with: uv sync --extra mcp"
    ) from exc


class MCPResourceInfo(BaseModel):
    """Summary of a concrete MCP resource."""

    uri: str
    name: str
    description: str = ""
    mime_type: str | None = None


class MCPResourceTemplateInfo(BaseModel):
    """Summary of a parameterized MCP resource template."""

    uri_template: str
    name: str
    description: str = ""
    mime_type: str | None = None


class MCPResourceCatalog(BaseModel):
    """Combined list of concrete resources and resource templates on an MCP server."""

    server: str
    resources: list[MCPResourceInfo] = Field(default_factory=list)
    templates: list[MCPResourceTemplateInfo] = Field(default_factory=list)


class MCPResourceContent(BaseModel):
    """Decoded text payload returned by `read_mcp_resource`."""

    server: str
    uri: str
    mime_type: str | None = None
    content: str


class MCPPromptInfo(BaseModel):
    """Summary of an MCP prompt template."""

    name: str
    description: str = ""
    arguments: list[str] = Field(default_factory=list)


class MCPPromptMessageText(BaseModel):
    """One rendered message from an MCP prompt."""

    role: str
    text: str


class MCPPromptRendered(BaseModel):
    """Rendered MCP prompt returned by `get_mcp_prompt`."""

    server: str
    name: str
    description: str | None = None
    messages: list[MCPPromptMessageText] = Field(default_factory=list)


def _extract_content_text(block: Any) -> str:
    if isinstance(block, str):
        return block
    text = getattr(block, "text", None)
    if isinstance(text, str):
        return text
    blob = getattr(block, "blob", None)
    if isinstance(blob, (bytes, bytearray)):
        return blob.decode("utf-8", errors="replace")
    return str(block)


@dataclass(kw_only=True)
class MCPResourcesAndPromptsCapability(AbstractCapability[Any]):
    """Expose an MCP server's resources and prompts as typed `read_only` tools."""

    server_name: str
    client: Client
    id: str | None = None

    def __post_init__(self) -> None:
        if self.id is None:
            self.id = f"mcp_resources_prompts_{self.server_name}"

    def get_toolset(self) -> AbstractToolset[Any]:
        toolset: FunctionToolset[Any] = FunctionToolset(
            id=self.id or "mcp_resources_prompts"
        )

        @toolset.tool_plain(metadata={"read_only": True})
        async def list_mcp_resources() -> MCPResourceCatalog:
            """List concrete resources and URI templates advertised by the MCP server."""
            raw_res = await self.client.list_resources()
            raw_tpl = await self.client.list_resource_templates()
            resources = [
                MCPResourceInfo(
                    uri=str(r.uri),
                    name=str(getattr(r, "name", "") or r.uri),
                    description=str(getattr(r, "description", "") or ""),
                    mime_type=getattr(r, "mime_type", None) or getattr(r, "mimeType", None),
                )
                for r in raw_res
            ]
            templates = [
                MCPResourceTemplateInfo(
                    uri_template=str(
                        getattr(t, "uri_template", None) or getattr(t, "uriTemplate", "")
                    ),
                    name=str(getattr(t, "name", "") or ""),
                    description=str(getattr(t, "description", "") or ""),
                    mime_type=getattr(t, "mime_type", None) or getattr(t, "mimeType", None),
                )
                for t in raw_tpl
            ]
            return MCPResourceCatalog(
                server=self.server_name,
                resources=resources,
                templates=templates,
            )

        @toolset.tool_plain(metadata={"read_only": True})
        async def read_mcp_resource(uri: str) -> MCPResourceContent:
            """Read a concrete or templated MCP resource URI (e.g. `workbench://stats`)."""
            blocks = await self.client.read_resource(uri)
            mime_type: str | None = None
            chunks: list[str] = []
            for blk in blocks or ():
                if mime_type is None:
                    mime_type = getattr(blk, "mime_type", None) or getattr(blk, "mimeType", None)
                chunks.append(_extract_content_text(blk))
            return MCPResourceContent(
                server=self.server_name,
                uri=uri,
                mime_type=mime_type,
                content="\n".join(chunks),
            )

        @toolset.tool_plain(metadata={"read_only": True})
        async def list_mcp_prompts() -> list[MCPPromptInfo]:
            """List reusable prompt templates advertised by the MCP server."""
            raw_prompts = await self.client.list_prompts()
            out: list[MCPPromptInfo] = []
            for p in raw_prompts:
                raw_args = getattr(p, "arguments", None) or ()
                arg_names = [str(getattr(a, "name", a)) for a in raw_args]
                out.append(
                    MCPPromptInfo(
                        name=str(p.name),
                        description=str(getattr(p, "description", "") or ""),
                        arguments=arg_names,
                    )
                )
            return out

        @toolset.tool_plain(metadata={"read_only": True})
        async def get_mcp_prompt(
            name: str,
            arguments: dict[str, Any] | None = None,
        ) -> MCPPromptRendered:
            """Render a named MCP prompt template with optional arguments."""
            res = await self.client.get_prompt(name, arguments or {})
            rendered_msgs = [
                MCPPromptMessageText(
                    role=str(getattr(m, "role", "user")),
                    text=_extract_content_text(getattr(m, "content", "")),
                )
                for m in (getattr(res, "messages", None) or ())
            ]
            return MCPPromptRendered(
                server=self.server_name,
                name=name,
                description=getattr(res, "description", None),
                messages=rendered_msgs,
            )

        return toolset
