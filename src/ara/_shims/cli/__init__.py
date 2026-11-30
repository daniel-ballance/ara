"""Quarantined Pax / Typer CLI integration shims used by `ara.cli`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

ARA_PROVIDERS_PLUGIN_FACTORY = "ara.plugins.providers:AraProvidersPlugin"

DEFAULT_PAX_PLUGINS: tuple[str, ...] = (
    "persistence",
    "mcp",
    "hooks",
    "notifications",
    "ask_user",
)

_KNOWN_PAX_PLUGIN_FACTORIES: dict[str, str] = {
    "ara_providers": ARA_PROVIDERS_PLUGIN_FACTORY,
    "persistence": "pydantic_ai_pax.runtime.sessions",
    "mcp": "pydantic_ai_pax.mcp",
    "hooks": "pydantic_ai_pax.builtin_plugins.hooks",
    "notifications": "pydantic_ai_pax.builtin_plugins.notifications",
    "ask_user": "pydantic_ai_pax.builtin_plugins.ask_user_menu",
}

lazy from ara._shims.cli.interactive import launch_interactive
from ara._shims.cli.passthrough import (
    PASSTHROUGH_SETTINGS,
    PaxPassthroughGroup,
    PaxSessionOptions,
    exec_pax,
    extract_model_arg,
    extract_pax_session_options,
    is_pax_no_agent_invocation,
    uses_pax_cli_only_flags,
)
lazy from ara._shims.cli.web_remote import detect_remote_host, launch_web_remote


def _resolve_pax_plugin_entry(entry: str | Mapping[str, Any]) -> Any:
    """Resolve a plugin ID string or `{id, factory?, settings?}` mapping into `PluginSettings`."""
    from pydantic_ai_pax.app import DEFAULT_PLUGINS as PAX_DEFAULT_PLUGINS
    from pydantic_ai_pax.config import PluginSettings

    pax_defaults_by_id = {p.id: p for p in PAX_DEFAULT_PLUGINS}

    if isinstance(entry, str):
        plugin_id = entry.strip()
        factory = _KNOWN_PAX_PLUGIN_FACTORIES.get(plugin_id)
        if factory is not None:
            return PluginSettings(id=plugin_id, factory=factory)
        pax_default = pax_defaults_by_id.get(plugin_id)
        if pax_default is not None:
            return pax_default.model_copy(update={"enabled": True})
        raise ValueError(
            f"Unknown Pax plugin ID {plugin_id!r}. Use a built-in Pax plugin ID "
            "(e.g. 'persistence', 'mcp', 'hooks', 'notifications', 'ask_user') "
            "or a `{id, factory, settings?}` mapping."
        )

    if isinstance(entry, Mapping):
        plugin_id = str(entry.get("id") or "").strip()
        if not plugin_id:
            raise ValueError(f"Pax plugin mapping must include a non-empty `id`: {entry!r}")
        raw_settings = entry.get("settings")
        settings = dict(raw_settings) if isinstance(raw_settings, Mapping) else {}
        factory = entry.get("factory")
        if factory is not None:
            return PluginSettings(id=plugin_id, factory=str(factory), settings=settings)
        known_factory = _KNOWN_PAX_PLUGIN_FACTORIES.get(plugin_id)
        if known_factory is not None:
            return PluginSettings(id=plugin_id, factory=known_factory, settings=settings)
        pax_default = pax_defaults_by_id.get(plugin_id)
        if pax_default is not None:
            merged_settings = {**pax_default.settings, **settings}
            return pax_default.model_copy(update={"enabled": True, "settings": merged_settings})
        raise ValueError(
            f"Unknown Pax plugin ID {plugin_id!r} without an explicit `factory`."
        )

    raise ValueError(f"Invalid Pax plugin entry: {entry!r}")


def extract_agent_metadata(agent: Any) -> Mapping[str, Any] | None:
    """Read static `metadata` attached to an `Agent` (e.g. from YAML `AgentSpec.metadata`).

    SHIM(pydantic-ai): `Agent` stores static `metadata` on private `_metadata`
    without exposing a public `.metadata` attribute yet.
    Remove when: `pydantic_ai.Agent` exposes a public `.metadata` property.
    """
    meta = getattr(agent, "metadata", None)
    if meta is None:
        meta = getattr(agent, "_metadata", None)
    return meta if isinstance(meta, Mapping) else None


def build_ara_pax_plugins(
    *,
    agent_metadata: Mapping[str, Any] | None = None,
    configured_plugins: Sequence[str | Mapping[str, Any]] | None = None,
    web_settings: dict[str, Any] | None = None,
) -> tuple[Any, ...]:
    """Build Pax `builtin_plugins` for Ara using layered precedence.

    Precedence (highest to lowest):
      1. Agent YAML `metadata.pax_plugins` (per-agent override)
      2. `AraSettings.pax_plugins` (`ARA_PAX_PLUGINS` > `.env` > `.ara.toml` > `~/.config/ara/config.toml`)
      3. `DEFAULT_PAX_PLUGINS` (`persistence`, `mcp`, `hooks`, `notifications`, `ask_user`)

    `ara_providers` is always included so Ara's custom subscription prefixes
    (`chatgpt:`, `x:`, `claude:`, `google-ai:`) stay registered. For `--web-remote`,
    Pax's `web` plugin is attached and inherits `ask_user` from whether `"ask_user"`
    was selected. Pax's colliding plugins (`coder`, `repo_context`, `compaction`,
    `refinement`, `observability`) are omitted by default because Ara configures
    those capabilities in YAML.
    """
    from pydantic_ai_pax.config import PluginSettings

    yaml_plugins: Sequence[str | Mapping[str, Any]] | None = None
    if isinstance(agent_metadata, Mapping) and agent_metadata.get("pax_plugins") is not None:
        raw_yaml = agent_metadata["pax_plugins"]
        if not isinstance(raw_yaml, Sequence) or isinstance(raw_yaml, (str, bytes)):
            raise ValueError("`metadata.pax_plugins` in agent YAML must be a list of plugin IDs or mappings.")
        yaml_plugins = raw_yaml

    selected: Sequence[str | Mapping[str, Any]]
    if yaml_plugins is not None:
        selected = yaml_plugins
    elif configured_plugins is not None:
        selected = configured_plugins
    else:
        selected = DEFAULT_PAX_PLUGINS

    resolved: list[PluginSettings] = []
    seen_ids: set[str] = set()
    ask_user_selected = False

    for entry in selected:
        plugin = _resolve_pax_plugin_entry(entry)
        if plugin.id == "ask_user":
            ask_user_selected = True
            if web_settings is not None:
                continue
        if plugin.id == "web" and web_settings is not None:
            continue
        if plugin.id in seen_ids:
            continue
        seen_ids.add(plugin.id)
        resolved.append(plugin)

    if "ara_providers" not in seen_ids:
        resolved.insert(
            0, PluginSettings(id="ara_providers", factory=ARA_PROVIDERS_PLUGIN_FACTORY)
        )

    if web_settings is not None:
        resolved.append(
            PluginSettings(
                id="web",
                factory="pydantic_ai_pax.builtin_plugins.web",
                settings={**web_settings, "ask_user": ask_user_selected},
            )
        )

    return tuple(resolved)


__all__ = (
    "ARA_PROVIDERS_PLUGIN_FACTORY",
    "DEFAULT_PAX_PLUGINS",
    "PASSTHROUGH_SETTINGS",
    "PaxPassthroughGroup",
    "PaxSessionOptions",
    "build_ara_pax_plugins",
    "detect_remote_host",
    "exec_pax",
    "extract_agent_metadata",
    "extract_model_arg",
    "extract_pax_session_options",
    "is_pax_no_agent_invocation",
    "launch_interactive",
    "launch_web_remote",
    "uses_pax_cli_only_flags",
)
