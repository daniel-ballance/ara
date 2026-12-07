"""Runtime capabilities attached to bot workers: live `SOUL.md` persona and `Peers`."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai_harness.peers import Peers

from ara.core.bots.peers import (
    RemoteHubPeerClient,
    RemoteHubPeerConnection,
    RemoteHubPeerInbox,
)
from ara.core.bots.worker_settings import BotWorkerSettings


@dataclass(kw_only=True)
class BotPersonaCapability(AbstractCapability[Any]):
    """Inject the bot workspace's `SOUL.md`, `USER.md`, and `MEMORY.md` dynamically (re-read on change)."""

    workspace_dir: Path
    bot_handle: str | None = None
    id: str | None = "bot-persona"
    _cached_mtimes: tuple[float | None, ...] = field(default=(), init=False, repr=False)
    _cached_text: str = field(default="", init=False, repr=False)

    def get_instructions(self) -> str | None:
        files = (
            ("SOUL.md", self.workspace_dir / "SOUL.md"),
            ("USER.md", self.workspace_dir / "USER.md"),
            ("MEMORY.md", self.workspace_dir / "MEMORY.md"),
        )
        mtimes: list[float | None] = []
        for _label, path in files:
            try:
                mtimes.append(path.stat().st_mtime if path.is_file() else None)
            except OSError:
                mtimes.append(None)
        sig = tuple(mtimes)
        if sig != self._cached_mtimes:
            sections: list[str] = []
            for (label, path), mt in zip(files, mtimes, strict=True):
                if mt is None:
                    continue
                try:
                    content = path.read_text(encoding="utf-8").strip()
                except OSError:
                    continue
                if content:
                    sections.append(f"## {label}\n{content}")
            self._cached_text = "\n\n".join(sections)
            self._cached_mtimes = sig
        if not self._cached_text:
            return None
        header = f"Bot handle: @{self.bot_handle}\n\n" if self.bot_handle else ""
        return f"{header}{self._cached_text}"


def build_bot_worker_capabilities(workspace_dir: Path) -> list[AbstractCapability[Any]]:
    """Return `BotPersonaCapability` (when `SOUL.md` exists) and `Peers` (when Hub peer bus is configured)."""
    caps: list[AbstractCapability[Any]] = []
    worker_cfg = BotWorkerSettings()
    has_persona = any(
        (workspace_dir / name).is_file() for name in ("SOUL.md", "USER.md", "MEMORY.md")
    )
    if has_persona or worker_cfg.handle:
        caps.append(BotPersonaCapability(workspace_dir=workspace_dir, bot_handle=worker_cfg.handle))
    if worker_cfg.handle and worker_cfg.hub_peers_url and worker_cfg.hub_peers_token:
        client = RemoteHubPeerClient(
            base_url=worker_cfg.hub_peers_url,
            sender_handle=worker_cfg.handle,
            peer_token=worker_cfg.hub_peers_token.get_secret_value(),
            auth_token=(
                worker_cfg.hub_peers_auth_token.get_secret_value()
                if worker_cfg.hub_peers_auth_token
                else None
            ),
        )
        caps.append(
            Peers(
                RemoteHubPeerConnection(client),
                inbox=RemoteHubPeerInbox(client),
            )
        )
    return caps
