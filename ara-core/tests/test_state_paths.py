from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys

from ara.core.projects import ProjectRegistry, project_id_for_path
from ara.state_paths import migrate_legacy_dbs, resolve_project_state_layout


def test_registry_and_linked_worktree_share_layout(tmp_path, monkeypatch):
    config = tmp_path / "config"
    monkeypatch.setenv("ARA_CONFIG_DIR", str(config))
    workspace = tmp_path / "repo"
    workspace.mkdir()
    worktree = tmp_path / "linked"
    for args in (
        ["init", "-q"],
        ["-c", "user.email=test@example.org", "-c", "user.name=Test", "commit", "--allow-empty", "-qm", "initial"],
        ["worktree", "add", "-qb", "topic", str(worktree)],
    ):
        subprocess.run(["git", "-C", str(workspace), *args], check=True)
    project = ProjectRegistry().ensure_workspace(workspace)
    assert project.id == project_id_for_path(workspace)
    root = resolve_project_state_layout(workspace)
    assert root.state_dir == config / "project-state" / "projects" / project.id
    assert resolve_project_state_layout(worktree) == root
    assert resolve_project_state_layout(config / "scratch").state_dir.name == "scratch-legacy"


def test_sqlite_migration_copies_committed_wal_and_cleans_sidecars(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "config"))
    layout = resolve_project_state_layout(workspace)
    source = workspace / ".agent-memory.db"
    with closing(sqlite3.connect(source)) as live:
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("PRAGMA wal_autocheckpoint=0")
        live.execute("CREATE TABLE entries(value TEXT)")
        live.execute("INSERT INTO entries VALUES ('committed to WAL')")
        live.commit()
        assert Path(f"{source}-wal").is_file()
        migrate_legacy_dbs(workspace, layout)
        assert not any(Path(f"{source}{suffix}").exists() for suffix in ("", "-wal", "-shm"))
    assert layout.state_dir.stat().st_mode & 0o777 == 0o700
    assert layout.memory_db.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(layout.memory_db)) as copy:
        assert copy.execute("SELECT value FROM entries").fetchall() == [("committed to WAL",)]
    migrate_legacy_dbs(workspace, layout)


def test_migration_keeps_source_when_unlink_is_refused(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("ARA_CONFIG_DIR", str(tmp_path / "config"))
    layout = resolve_project_state_layout(tmp_path)
    source = tmp_path / ".agent-plan.db"
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("CREATE TABLE plans(value TEXT)")
    unlink = Path.unlink

    def refuse_legacy(path, *args, **kwargs):
        if path == source:
            raise PermissionError("read-only workspace")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse_legacy)
    migrate_legacy_dbs(tmp_path, layout)
    assert layout.plan_db.is_file() and source.is_file()
    assert "read-only workspace" in caplog.text
    migrate_legacy_dbs(tmp_path, layout)


def test_state_path_import_is_leaf():
    subprocess.run([sys.executable, "-c", """
import sys
import ara.state_paths
assert not {'ara.core','pydantic_ai','textual','ag_ui','a2ui','starlette','uvicorn','httpx2'} & sys.modules.keys()
"""], check=True)


def test_runtime_entry_points_bind_same_project_state_before_loading_agent(tmp_path, monkeypatch):
    import asyncio

    import uvicorn
    from pydantic_ai import Agent
    from pydantic_ai.models.test import TestModel

    from ara.core.headless import run_headless
    from ara.core.server import serve_agui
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
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: None)
    monkeypatch.setattr(AraTuiApp, "run", lambda self: None)
    serve_agui(agent_name="py", model_override="test", serve_web=False)
    assert asyncio.run(run_headless("Hello", agent_name="py", model_override="test")) == 0
    launch_tui(agent_name="py", model_override="test")
    assert loaded == [(workspace, expected, "chat")] * 3
