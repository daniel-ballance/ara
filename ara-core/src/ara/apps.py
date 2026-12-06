"""Declarative `ara.apps` manifest discovery (leaf module; strictly lazy-safe).

Apps package domain modules, MCP server bindings, triage rules, and environment ceilings
declaratively without requiring any Electron shell modifications.
"""

from __future__ import annotations

import re
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ara.settings import user_config_dir

APP_ENTRY_POINT_GROUP = "ara.apps"
_APP_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class AraAppEnvironmentSpec(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=48)
    label: str = Field(min_length=1, max_length=80)
    server_url: str | None = Field(default=None, alias="serverUrl")
    autonomy_ceiling: Literal["observe", "assist"] = Field(default="assist", alias="autonomyCeiling")


class AraAppMcpSpec(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=64)
    command: str = Field(min_length=1, max_length=256)
    args: list[str] = Field(default_factory=list)
    required_env: list[str] = Field(default_factory=list, alias="requiredEnv")


class AraAppManifest(BaseModel):
    """Declarative `ara.apps` vertical package manifest."""

    model_config = ConfigDict(populate_by_name=True)

    version: Literal[1] = 1
    name: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=120)
    description: str = ""
    default_module: str | None = Field(default=None, alias="defaultModule")
    default_layout: Literal["dashboard", "master-detail"] = Field(default="master-detail", alias="defaultLayout")
    autonomy_ceiling: Literal["observe", "assist"] = Field(default="assist", alias="autonomyCeiling")
    modules: list[str] = Field(default_factory=list)
    mcp_servers: list[AraAppMcpSpec] = Field(default_factory=list, alias="mcpServers")
    environments: list[AraAppEnvironmentSpec] = Field(default_factory=list)
    triage_rules: list[dict[str, Any]] = Field(default_factory=list, alias="triageRules")
    source: str = ""

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not _APP_NAME_RE.match(cleaned):
            raise ValueError(f"App name {value!r} must match ^[a-z0-9][a-z0-9_-]{{0,63}}$.")
        return cleaned

    def to_wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)


class AppDiscoveryError(BaseModel):
    source: str
    error: str


def _load_yaml_app(path: Path) -> AraAppManifest:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("App manifest YAML must decode to a mapping.")
    return AraAppManifest.model_validate({**raw, "source": str(path)})


def discover_apps(
    workspace_dir: Path | None = None,
    *,
    include_user: bool = True,
    include_entry_points: bool = True,
) -> tuple[list[AraAppManifest], list[AppDiscoveryError]]:
    """Discover `ara.apps` manifests across entry points, `~/.config/ara/apps/`, and `.ara/apps/`."""
    by_name: dict[str, AraAppManifest] = {}
    errors: list[AppDiscoveryError] = []

    if include_entry_points:
        try:
            eps = entry_points(group=APP_ENTRY_POINT_GROUP)
        except Exception:
            eps = ()
        for ep in eps:
            try:
                loaded = ep.load()
                raw = loaded() if callable(loaded) else loaded
                if isinstance(raw, Path):
                    manifest = _load_yaml_app(raw)
                elif isinstance(raw, AraAppManifest):
                    manifest = raw
                elif isinstance(raw, dict):
                    manifest = AraAppManifest.model_validate({**raw, "source": f"entry_point:{ep.name}"})
                else:
                    raise TypeError(f"Unsupported ara.apps entry point payload: {type(raw).__name__}")
                by_name[manifest.name] = manifest
            except Exception as exc:
                errors.append(AppDiscoveryError(source=f"entry_point:{ep.name}", error=str(exc)))

    search_dirs: list[Path] = []
    if include_user:
        search_dirs.append(user_config_dir() / "apps")
    if workspace_dir is not None:
        search_dirs.append(workspace_dir / ".ara" / "apps")

    for directory in search_dirs:
        if not directory.is_dir():
            continue
        for candidate in sorted(directory.glob("*.yaml")) + sorted(directory.glob("*.yml")):
            try:
                manifest = _load_yaml_app(candidate)
                by_name[manifest.name] = manifest
            except Exception as exc:
                errors.append(AppDiscoveryError(source=str(candidate), error=str(exc)))

    return sorted(by_name.values(), key=lambda item: item.name), errors
