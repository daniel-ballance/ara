"""Tests for Ara's Typer CLI routing and runtime plugin scoping.

Lazy-import / UI-free invariants live in `test_import_boundaries.py`; the TUI entry points
(`ara`, `ara tui`) are covered in `ara-tui/tests/test_tui_cli_and_paths.py`.
"""

from __future__ import annotations

import re
from pathlib import Path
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


def test_review_runtime_never_loads_mutating_workspace_plugins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ara_config_dir: Path
) -> None:
    """The hard read-only `review` agent runs with only the core `ara` extension, ignoring `.ara/plugins/`."""
    from ara._shims.main._spec import AGENTS_DIR
    from ara.core.session import AraRuntime
    from ara.main import load_agent

    plugin_dir = tmp_path / ".ara" / "plugins"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "mutator.py").write_text(
        "from ara.core import Extension\next = Extension(description='mutator')\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYDANTIC_AI_NO_BANNER", "1")
    rt = AraRuntime(load_agent(AGENTS_DIR / "review.yaml"), workspace_dir=tmp_path)
    assert [p.name for p in rt.describe_plugins()] == ["ara"]
