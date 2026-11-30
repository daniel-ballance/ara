"""Quarantined Pax / Typer CLI integration shims used by `ara.cli`."""

ARA_PROVIDERS_PLUGIN_FACTORY = "ara.plugins.providers:AraProvidersPlugin"

lazy from ara._shims.cli.interactive import launch_interactive
from ara._shims.cli.passthrough import (
    PASSTHROUGH_SETTINGS,
    PaxPassthroughGroup,
    exec_pax,
    extract_model_arg,
    is_pax_no_agent_invocation,
    uses_pax_cli_only_flags,
)
lazy from ara._shims.cli.web_remote import detect_remote_host, launch_web_remote

__all__ = (
    "ARA_PROVIDERS_PLUGIN_FACTORY",
    "PASSTHROUGH_SETTINGS",
    "PaxPassthroughGroup",
    "detect_remote_host",
    "exec_pax",
    "extract_model_arg",
    "is_pax_no_agent_invocation",
    "launch_interactive",
    "launch_web_remote",
    "uses_pax_cli_only_flags",
)
