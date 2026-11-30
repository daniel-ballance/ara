"""Quarantined Pax / Typer CLI integration shims used by `ara.cli`."""

from __future__ import annotations

from typing import Any

ARA_PROVIDERS_PLUGIN_FACTORY = "ara.plugins.providers:AraProvidersPlugin"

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


def build_ara_pax_plugins(
    *,
    ask_user: bool = True,
    web_settings: dict[str, Any] | None = None,
) -> tuple[Any, ...]:
    """Build Pax `builtin_plugins` for Ara without colliding with `ara.yaml`.

    Includes Ara's subscription providers plus Pax's non-colliding host plugins
    (`persistence`, `mcp`, `hooks`, `notifications`, and `ask_user` / `web`),
    while deliberately omitting Pax's `coder`, `repo_context`, `compaction`,
    `refinement`, and `observability` plugins (which Ara configures in YAML).
    """
    from pydantic_ai_pax.config import PluginSettings

    plugins: list[PluginSettings] = [
        PluginSettings(id="ara_providers", factory=ARA_PROVIDERS_PLUGIN_FACTORY),
        PluginSettings(id="persistence", factory="pydantic_ai_pax.runtime.sessions"),
        PluginSettings(id="mcp", factory="pydantic_ai_pax.mcp"),
        PluginSettings(id="hooks", factory="pydantic_ai_pax.builtin_plugins.hooks"),
        PluginSettings(id="notifications", factory="pydantic_ai_pax.builtin_plugins.notifications"),
    ]
    if web_settings is not None:
        plugins.append(
            PluginSettings(
                id="web",
                factory="pydantic_ai_pax.builtin_plugins.web",
                settings={**web_settings, "ask_user": ask_user},
            )
        )
    elif ask_user:
        plugins.append(
            PluginSettings(id="ask_user", factory="pydantic_ai_pax.builtin_plugins.ask_user_menu")
        )
    return tuple(plugins)


__all__ = (
    "ARA_PROVIDERS_PLUGIN_FACTORY",
    "PASSTHROUGH_SETTINGS",
    "PaxPassthroughGroup",
    "PaxSessionOptions",
    "build_ara_pax_plugins",
    "detect_remote_host",
    "exec_pax",
    "extract_model_arg",
    "extract_pax_session_options",
    "is_pax_no_agent_invocation",
    "launch_interactive",
    "launch_web_remote",
    "uses_pax_cli_only_flags",
)
