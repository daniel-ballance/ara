"""Typer + Rich CLI for Ara (`ara-core`, Textual AG-UI TUI, and Web UI server)."""

from __future__ import annotations

from ara.cli.app import (
    AGENTS_DIR,
    _start_tui,
    app,
    console,
    launch,
    list_agents,
    list_providers,
    login,
    run_prompt,
    run_tui,
    serve_core,
    show_logs,
    trust_cmd,
)
from ara.cli.bots import bots_app
from ara.cli.evals import run_evals
from ara.cli.perf import _perf_value, show_perf
from ara.cli.pkg import (
    pkg_app,
    pkg_check,
    pkg_disable,
    pkg_enable,
    pkg_install,
    pkg_list,
    pkg_remove,
    pkg_update,
)
from ara.cli.sessions import (
    delete_saved_session,
    fork_saved_session,
    list_saved_sessions,
    sessions_app,
    show_saved_session,
)

__all__ = [
    "AGENTS_DIR",
    "_perf_value",
    "_start_tui",
    "app",
    "bots_app",
    "console",
    "delete_saved_session",
    "fork_saved_session",
    "launch",
    "list_agents",
    "list_providers",
    "list_saved_sessions",
    "login",
    "pkg_app",
    "pkg_check",
    "pkg_disable",
    "pkg_enable",
    "pkg_install",
    "pkg_list",
    "pkg_remove",
    "pkg_update",
    "run_evals",
    "run_prompt",
    "run_tui",
    "serve_core",
    "sessions_app",
    "show_logs",
    "show_perf",
    "show_saved_session",
    "trust_cmd",
]
