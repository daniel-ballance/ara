"""Quarantined Pax / Typer CLI integration shims used by `ara.cli`."""

lazy from ara._shims.cli._session import extract_agent_metadata, prepare_pax_session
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

__all__ = (
    "PASSTHROUGH_SETTINGS",
    "PaxPassthroughGroup",
    "PaxSessionOptions",
    "detect_remote_host",
    "exec_pax",
    "extract_agent_metadata",
    "extract_model_arg",
    "extract_pax_session_options",
    "is_pax_no_agent_invocation",
    "launch_interactive",
    "launch_web_remote",
    "prepare_pax_session",
    "uses_pax_cli_only_flags",
)
