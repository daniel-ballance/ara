"""Persistent `ModuleSurfaceState` scope helpers (`owner_kind="module"`)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

_MODULE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
MODULE_SCOPE_PREFIX = "mod:"


def normalize_module_id(raw: str) -> str:
    cleaned = str(raw).strip().lower()
    if not cleaned or not _MODULE_ID_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid module_id {raw!r}: use lowercase slug [a-z0-9][a-z0-9_-]* (1-64 chars)."
        )
    return cleaned


def module_scope_id(module_id: str) -> str:
    """Canonical scope key for a persistent operational module (disjoint from thread IDs)."""
    return f"{MODULE_SCOPE_PREFIX}{normalize_module_id(module_id)}"


def is_module_scope(scope_id: str) -> bool:
    return isinstance(scope_id, str) and scope_id.startswith(MODULE_SCOPE_PREFIX)


def module_surface_path(sessions_dir: Path, scope_id: str) -> Path | None:
    """Resolve a canonical module sidecar in a namespace disjoint from session files."""
    if not is_module_scope(scope_id):
        return None
    module_id = scope_id.removeprefix(MODULE_SCOPE_PREFIX)
    if scope_id != module_scope_id(module_id):
        raise ValueError("Module surface scope must use its canonical ID.")
    return sessions_dir / "modules" / f"{module_id}.surfaces.json"


class ModuleDescriptor(BaseModel):
    """Metadata for a mounted persistent operational module."""

    model_config = ConfigDict(populate_by_name=True)

    module_id: str = Field(alias="moduleId")
    scope_id: str = Field(alias="scopeId")
    template_name: str | None = Field(default=None, alias="templateName")
    title: str = ""
    mounted_at: datetime = Field(default_factory=lambda: datetime.now(UTC), alias="mountedAt")
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC), alias="updatedAt")

    def to_wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)
