"""TUI entry points: `ara` / `ara tui` CLI routing, project-state binding, and lazy customization loading."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from ara.cli import app
from ara.core.projects import ProjectRegistry

runner = CliRunner()


def test_cli_root_and_tui_alias_invoke_launch_tui(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bare `ara` and `ara tui` both route to `launch_tui` with the parsed options forwarded."""
    import ara.tui.app as tui_app_mod

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(tui_app_mod, "launch_tui", lambda **kwargs: calls.append(kwargs))

    res_root = runner.invoke(app, ["-a", "py", "-m", "chatgpt:gpt-6.2-sol", "-p", "hi", "-c"])
    assert res_root.exit_code == 0, res_root.output
    root = calls[-1]
    assert root["agent_name"] == "py"
    assert root["model_override"] == "chatgpt:gpt-6.2-sol"
    assert root["initial_prompt"] == "hi"
    assert root["continue_session"] is True
    assert root["url"] is None and root["token"] is None and root["resume_session"] is None

    res_alias = runner.invoke(
        app,
        ["tui", "--url", "http://127.0.0.1:8000/ag-ui", "--token", "tok-123", "--resume", "abc123"],
    )
    assert res_alias.exit_code == 0, res_alias.output
    alias = calls[-1]
    assert alias["url"] == "http://127.0.0.1:8000/ag-ui"
    assert alias["token"] == "tok-123"
    assert alias["resume_session"] == "abc123"


def test_launch_tui_binds_project_state_before_loading_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`launch_tui` migrates legacy DBs and binds the same project state dir as `ara serve` / `ara run`."""
    from pydantic_ai import Agent
    from pydantic_ai.models.test import TestModel

    from ara.tui.app import AraTuiApp, launch_tui

    config = tmp_path / "config"
    workspace = tmp_path / "work"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("ARA_CONFIG_DIR", str(config))
    monkeypatch.setenv("ARA_OTEL_ENABLED", "false")
    project = ProjectRegistry().add(str(workspace), mode="chat")
    expected = config / "project-state" / "projects" / project.id
    legacy = workspace / ".agent-memory.db"
    with closing(sqlite3.connect(legacy)) as conn:
        conn.execute("CREATE TABLE notes(text TEXT)")
    loaded = []

    def fake_load(path, *, workspace_dir, state_dir, mode, model):
        assert not legacy.exists()
        assert (expected / "memory.db").is_file()
        loaded.append((workspace_dir, state_dir, mode))
        return Agent(TestModel(), name="py")

    monkeypatch.setattr("ara.main.load_bound_agent", fake_load)
    monkeypatch.setattr(AraTuiApp, "run", lambda self: None)
    launch_tui(agent_name="py", model_override="test")
    assert loaded == [(workspace, expected, "chat")]


def test_tui_customizations_do_not_import_pydantic_ai(tmp_path: Path) -> None:
    """Remote `--url` TUI customization loading never pulls in `pydantic_ai`."""
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from ara.tui.customizations import TuiCustomizations\n"
        f"c = TuiCustomizations.for_workspace(Path({str(tmp_path)!r}))\n"
        "c.reload()\n"
        "assert 'pydantic_ai' not in sys.modules, 'pydantic_ai was eagerly imported!'\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
