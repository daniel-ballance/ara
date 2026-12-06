"""Tests for Ara's Typer CLI routing and strict lazy-import / UI-free invariants."""

from __future__ import annotations

import re
import subprocess
import sys
from typing import Any

import pytest
from typer.testing import CliRunner

from ara.cli import app

runner = CliRunner()
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _plain(text: str) -> str:
    return _ANSI_RE.sub("", text)


def test_cli_help_and_list_commands() -> None:
    help_res = runner.invoke(app, ["--help"], env={"NO_COLOR": "1", "TERM": "dumb"})
    assert help_res.exit_code == 0
    help_out = _plain(help_res.output)
    for cmd in (
        "tui",
        "run",
        "serve",
        "eval",
        "perf",
        "logs",
        "list",
        "providers",
        "login",
        "trust",
        "sessions",
        "pkg",
    ):
        assert cmd in help_out
    assert "Web UI" in help_out
    assert "claude-sonnet-4-6" not in help_out

    serve_help = runner.invoke(app, ["serve", "--help"], env={"NO_COLOR": "1", "TERM": "dumb"})
    assert serve_help.exit_code == 0
    serve_out = _plain(serve_help.output)
    assert "Web UI" in serve_out
    assert "--web" in serve_out
    assert "--hub" in serve_out
    assert "claude-sonnet-4-6" not in serve_out

    list_res = runner.invoke(app, ["list"])
    assert list_res.exit_code == 0
    assert "ara" in list_res.output
    assert "py" in list_res.output
    assert "review" in list_res.output


def test_cli_root_and_tui_alias_invoke_launch_tui(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def fake_launch_tui(**kwargs: Any) -> None:
        calls.append(kwargs)

    import ara.tui.app as tui_app_mod

    monkeypatch.setattr(tui_app_mod, "launch_tui", fake_launch_tui)

    res_root = runner.invoke(app, ["-a", "py", "-m", "chatgpt:gpt-6.2-sol", "-p", "hi", "-c"])
    assert res_root.exit_code == 0, res_root.output
    assert calls[-1] == {
        "agent_name": "py",
        "model_override": "chatgpt:gpt-6.2-sol",
        "url": None,
        "token": None,
        "permission_mode": None,
        "initial_prompt": "hi",
        "continue_session": True,
        "resume_session": None,
    }

    res_alias = runner.invoke(
        app,
        ["tui", "--url", "http://127.0.0.1:8000/ag-ui", "--token", "tok-123", "--resume", "abc123"],
    )
    assert res_alias.exit_code == 0, res_alias.output
    assert calls[-1]["url"] == "http://127.0.0.1:8000/ag-ui"
    assert calls[-1]["token"] == "tok-123"
    assert calls[-1]["resume_session"] == "abc123"


def test_cli_run_forwards_to_headless(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    async def fake_run_headless(prompt: str, **kwargs: Any) -> int:
        seen.append({"prompt": prompt, **kwargs})
        return 0

    import ara.core.headless as headless_mod

    monkeypatch.setattr(headless_mod, "run_headless", fake_run_headless)

    res = runner.invoke(app, ["run", "Summarize README", "-a", "py", "-c", "--json"])
    assert res.exit_code == 0, res.output
    assert seen[-1]["prompt"] == "Summarize README"
    assert seen[-1]["agent_name"] == "py"
    assert seen[-1]["continue_session"] is True
    assert seen[-1]["json_events"] is True


def test_cli_and_settings_lazy_import_invariant() -> None:
    """Importing `ara.cli`, `ara.settings`, and `ara.telemetry` must not eagerly load heavy/UI/OTel SDK deps."""
    code = (
        "import sys, ara.cli, ara.settings, ara.telemetry; "
        "bad = [m for m in ('pydantic_ai', 'textual', 'ag_ui', 'starlette', 'uvicorn', 'httpx2', "
        "'claude_agent_sdk', 'acp', 'fastmcp', 'openai', 'stackone_defender', 'opentelemetry.sdk') "
        "if m in sys.modules]; "
        "assert not bad, f'Eagerly imported: {bad}'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_core_is_ui_framework_free_and_fastmcp_lazy() -> None:
    """Importing `ara.core` submodules must never pull in Textual or eagerly load FastMCP."""
    code = (
        "import sys, ara.core, ara.core.a2ui, ara.core.plugins, "
        "ara.core.sessions, ara.core.session, ara.core.server, "
        "ara.core.headless, ara.core.mcp_plugin; "
        "assert 'textual' not in sys.modules, 'ara.core must stay UI-framework-free'; "
        "assert 'fastmcp' not in sys.modules, 'ara.core.mcp_plugin must keep fastmcp lazy'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout
