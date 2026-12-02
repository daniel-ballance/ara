"""Tests for Ara's Typer CLI routing and strict lazy-import invariants."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import pytest
from typer.testing import CliRunner

from ara.cli import app

runner = CliRunner()


def test_cli_help_and_list_commands() -> None:
    help_res = runner.invoke(app, ["--help"])
    assert help_res.exit_code == 0
    for cmd in ("tui", "serve", "list", "providers", "login"):
        assert cmd in help_res.output

    list_res = runner.invoke(app, ["list"])
    assert list_res.exit_code == 0
    assert "ara" in list_res.output
    assert "py" in list_res.output


def test_cli_root_and_tui_alias_invoke_launch_tui(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def fake_launch_tui(**kwargs: Any) -> None:
        calls.append(kwargs)

    import ara.tui.app as tui_app_mod

    monkeypatch.setattr(tui_app_mod, "launch_tui", fake_launch_tui)

    res_root = runner.invoke(app, ["-a", "py", "-m", "chatgpt:gpt-6.2-sol", "-p", "hi"])
    assert res_root.exit_code == 0, res_root.output
    assert calls[-1] == {
        "agent_name": "py",
        "model_override": "chatgpt:gpt-6.2-sol",
        "url": None,
        "permission_mode": None,
        "initial_prompt": "hi",
    }

    res_alias = runner.invoke(app, ["tui", "--url", "http://127.0.0.1:8000/ag-ui"])
    assert res_alias.exit_code == 0, res_alias.output
    assert calls[-1]["url"] == "http://127.0.0.1:8000/ag-ui"


def test_cli_and_settings_lazy_import_invariant() -> None:
    """Importing `ara.cli` and `ara.settings` must not eagerly load heavy/UI/optional deps."""
    code = (
        "import sys, ara.cli, ara.settings; "
        "bad = [m for m in ('pydantic_ai', 'textual', 'ag_ui', 'starlette', 'uvicorn', 'httpx2', "
        "'claude_agent_sdk', 'acp', 'fastmcp', 'openai', 'stackone_defender') "
        "if m in sys.modules]; "
        "assert not bad, f'Eagerly imported: {bad}'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_core_is_ui_framework_free() -> None:
    """Importing `ara.core` and its submodules must never pull in Textual."""
    code = (
        "import sys, ara.core, ara.core.a2ui, ara.core.plugins, ara.core.session, ara.core.server; "
        "assert 'textual' not in sys.modules, 'ara.core must stay UI-framework-free'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout
