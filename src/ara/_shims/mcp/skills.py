"""SHIM(pydantic-ai-harness): Discover & load MCP Skills (`io.modelcontextprotocol/skills`).

Why this shim exists:
  FastMCP 4.2+ serves `fastmcp.skills.Skill` packages natively via
  `SkillCatalogProvider` (`skills/list`, `skills/get`, and `skill://...`
  resources), but `pydantic_ai_harness.Skills` currently only loads local
  filesystem directories (`.ara/skills`, `.agents/skills`, etc.).

What this shim provides:
  `MCPSkillsCapability` discovers skills from a `fastmcp.Client` opted into
  `SkillsClientExtension()`, injects ONLY a concise skill catalog (name +
  description) into instructions so there is zero turn-0 body bloat, and
  exposes two `read_only=True` tools (`list_mcp_skills`, `load_mcp_skill`) that
  fold cleanly into Ara's `CodeMode` and speculate under `speculate: declared`.

Remove when:
  `pydantic_ai_harness.Skills` supports discovering and loading skills from
  connected `MCPToolset` servers (`io.modelcontextprotocol/skills`) directly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.tools import RunContext
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset

try:
    from fastmcp import Client
    from fastmcp.skills.client import SkillsClientExtension
except ImportError as exc:  # pragma: no cover - guarded optional extra
    raise ImportError(
        "MCP Skills shim requires the `mcp` extra (`fastmcp>=4.0.0`). "
        "Install with: uv sync --extra mcp"
    ) from exc


class MCPSkillSummary(BaseModel):
    """Compact catalog entry for one skill served over `io.modelcontextprotocol/skills`."""

    server: str
    name: str
    description: str
    uri: str
    files: list[str] = Field(default_factory=list)


class MCPSkillContent(BaseModel):
    """Loaded text content of an MCP skill's `SKILL.md` or supporting file."""

    server: str
    name: str
    uri: str
    content: str
    available_files: list[str] = Field(default_factory=list)


def _extract_resource_text(contents: Any) -> str:
    """Normalize FastMCP `read_resource` return blocks into a single UTF-8 string."""
    parts: list[str] = []
    for item in contents or ():
        text = getattr(item, "text", None)
        if isinstance(text, str):
            parts.append(text)
            continue
        blob = getattr(item, "blob", None)
        if isinstance(blob, (bytes, bytearray)):
            parts.append(blob.decode("utf-8", errors="replace"))
    return "\n".join(parts)


@dataclass(kw_only=True)
class MCPSkillsCapability(AbstractCapability[Any]):
    """Expose MCP-served skills (`io.modelcontextprotocol/skills`) as deferred read-only tools.

    Pass a `fastmcp.Client` (constructed with `extensions=[SkillsClientExtension()]`)
    or a `client_factory` returning one. Keep `server_name` short so multiple
    MCP skill servers can coexist cleanly.
    """

    server_name: str
    client: Client
    id: str | None = None
    _catalog: list[MCPSkillSummary] = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.id is None:
            self.id = f"mcp_skills_{self.server_name}"

    async def refresh_catalog(self) -> list[MCPSkillSummary]:
        """Query `skills/list` on the MCP server and cache compact summaries."""
        raw_skills = await self.client.list_skills()
        entries: list[MCPSkillSummary] = []
        for sk in raw_skills:
            fm = sk.frontmatter
            resources = getattr(sk, "resources", None) or ()
            file_uris = [str(getattr(r, "uri", "")) for r in resources if getattr(r, "uri", None)]
            entries.append(
                MCPSkillSummary(
                    server=self.server_name,
                    name=str(fm.name),
                    description=str(fm.description or ""),
                    uri=str(sk.uri),
                    files=file_uris,
                )
            )
        entries.sort(key=lambda item: (item.name, item.uri))
        self._catalog = entries
        return list(entries)

    async def before_run(self, ctx: RunContext[Any]) -> None:
        del ctx
        if not self._catalog:
            try:
                await self.refresh_catalog()
            except Exception:
                # Server may not advertise `io.modelcontextprotocol/skills`; stay silent.
                self._catalog = []

    def get_instructions(self) -> Any:
        def _render(_ctx: RunContext[Any]) -> str | None:
            if not self._catalog:
                return None
            lines = [
                f"Available MCP Skills from `{self.server_name}` "
                "(call `load_mcp_skill(name=...)` to load full instructions on demand):"
            ]
            for sk in self._catalog:
                lines.append(f"- `{sk.name}`: {sk.description}")
            return "\n".join(lines)

        return _render

    def get_toolset(self) -> AbstractToolset[Any]:
        toolset: FunctionToolset[Any] = FunctionToolset(id=self.id or "mcp_skills")

        @toolset.tool_plain(metadata={"read_only": True})
        async def list_mcp_skills() -> list[MCPSkillSummary]:
            """List available skills advertised by the connected MCP server."""
            return await self.refresh_catalog()

        @toolset.tool_plain(metadata={"read_only": True})
        async def load_mcp_skill(
            name: str,
            file_path: str | None = None,
        ) -> MCPSkillContent:
            """Load an MCP skill's `SKILL.md` (or a supporting file like `references/patterns.md`)."""
            catalog = self._catalog or await self.refresh_catalog()
            match = next((s for s in catalog if s.name == name), None)
            if match is None:
                available = ", ".join(s.name for s in catalog) or "(none)"
                raise ValueError(
                    f"MCP skill {name!r} not found on `{self.server_name}`. Available: {available}."
                )

            target_uri = match.uri
            if file_path:
                clean = file_path.lstrip("/")
                matched_uri = next(
                    (u for u in match.files if u.endswith(f"/{clean}") or u == file_path),
                    None,
                )
                if matched_uri is None:
                    raise ValueError(
                        f"File {file_path!r} not found in skill {name!r}. "
                        f"Available URIs: {match.files}"
                    )
                target_uri = matched_uri

            contents = await self.client.read_resource(target_uri)
            return MCPSkillContent(
                server=self.server_name,
                name=match.name,
                uri=target_uri,
                content=_extract_resource_text(contents),
                available_files=match.files,
            )

        return toolset


def make_skills_client_extension() -> SkillsClientExtension:
    """Helper returning `SkillsClientExtension()` for configuring `fastmcp.Client`."""
    return SkillsClientExtension()
