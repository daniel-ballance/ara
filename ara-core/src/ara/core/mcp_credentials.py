"""Per-runtime MCP credentials, bound to the non-secret configuration of one target."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel
from pydantic_core import to_json

if TYPE_CHECKING:
    from ara.core.mcp_config import MCPServerConfig


def compute_mcp_target_digest(cfg: MCPServerConfig) -> str:
    """Hash target identity and declared credential names without credential values."""
    if cfg.server is not None:
        target = ("in_process",)
    elif cfg.url:
        try:
            parts = urlsplit(cfg.url)
            authority = parts.netloc.rsplit("@", 1)
            authority[-1] = authority[-1].lower()
            url = urlunsplit((parts.scheme, "@".join(authority), parts.path or "/", parts.query, parts.fragment))
        except ValueError:
            url = cfg.url
        target = ("http", url)
    else:
        target = ("stdio", cfg.command, cfg.args, cfg.cwd)
    payload = (
        target, sorted(cfg.public_env.items()), sorted({name.lower() for name in cfg.header_names}),
        sorted(set(cfg.env_names)),
    )
    return hashlib.sha256(to_json(payload)).hexdigest()


class McpCredentialOverride(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="forbid", strict=True, hide_input_in_errors=True,
    )

    target_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    env_secrets: dict[str, str] = Field(default_factory=dict, repr=False)
    header_secrets: dict[str, str] = Field(default_factory=dict, repr=False)

    def matches(self, cfg: MCPServerConfig) -> bool:
        return (
            cfg.managed_secrets and cfg.server is None
            and self.target_digest == compute_mcp_target_digest(cfg)
        )

    def satisfies(self, cfg: MCPServerConfig) -> bool:
        return (
            self.matches(cfg)
            and set(self.env_secrets) == set(cfg.env_names)
            and {name.lower() for name in self.header_secrets} == {name.lower() for name in cfg.header_names}
            and len(self.header_secrets) == len({name.lower() for name in self.header_secrets})
            and all(self.env_secrets.values()) and all(self.header_secrets.values())
            and not any("\x00" in value for value in self.env_secrets.values())
            and not any("\r" in value or "\n" in value or "\x00" in value for value in self.header_secrets.values())
            and (not self.env_secrets or (cfg.command is not None and not cfg.url))
            and (not self.header_secrets or cfg.url is not None)
        )


class McpCredentialError(ValueError):
    """A safe error returned to the credentials client."""


class McpCredentialsRequired(McpCredentialError):
    def __init__(self) -> None:
        super().__init__("Credentials required for managed MCP server")


class McpCredentialOverlayStore:
    """Own memory-only overrides and an opaque revision used for generation reloads."""

    def __init__(self) -> None:
        self._entries: dict[str, McpCredentialOverride] = {}
        self._revision = 0
        self._closed = False

    @property
    def revision(self) -> int:
        return self._revision

    def matching(self, cfg: MCPServerConfig) -> McpCredentialOverride | None:
        entry = self._entries.get(cfg.name)
        return entry if entry is not None and entry.satisfies(cfg) else None

    def replace(
        self, entries: Mapping[str, McpCredentialOverride], configs: Mapping[str, MCPServerConfig],
    ) -> int:
        if self._closed:
            raise McpCredentialError("MCP credential store is closed.")
        for name, entry in entries.items():
            cfg = configs.get(name)
            if cfg is None or not entry.matches(cfg):
                raise McpCredentialError("MCP credential target digest does not match a managed server.")
            if not entry.satisfies(cfg):
                raise McpCredentialError("MCP credentials do not match the target's declared credential names.")
        if self._entries != entries:
            self._entries = {name: entry.model_copy(deep=True) for name, entry in entries.items()}
            self._revision += 1
        return self.revision

    def discard(self, name: str) -> None:
        if self._entries.pop(name, None) is not None:
            self._revision += 1

    def clear(self) -> None:
        if self._entries:
            self._entries.clear()
            self._revision += 1

    def close(self) -> None:
        self._closed = True
        self.clear()
