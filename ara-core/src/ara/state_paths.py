"""Canonical project state paths and offline-independent SQLite migration."""

import hashlib
import logging
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from ara.settings import user_config_dir

logger = logging.getLogger(__name__)


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")[:24] or "project"


def project_id_for_path(path: Path) -> str:
    resolved = path.resolve()
    digest = hashlib.sha256(str(resolved).encode()).hexdigest()[:6]
    return f"{_slugify(resolved.name)}-{digest}"


def _linked_worktree_root(workspace: Path) -> Path:
    """Resolve the main workspace of a linked worktree using its gitdir metadata."""
    try:
        marker = (workspace / ".git").read_text().strip()
        if not marker.startswith("gitdir: "):
            return workspace
        gitdir = (workspace / marker.removeprefix("gitdir: ")).resolve()
        common = (gitdir / (gitdir / "commondir").read_text().strip()).resolve()
        if common.name == ".git":
            return common.parent
    except (OSError, UnicodeError):
        pass
    return workspace


@dataclass(frozen=True, slots=True)
class StateLayout:
    state_dir: Path

    @property
    def memory_db(self) -> Path:
        return self.state_dir / "memory.db"

    @property
    def plan_db(self) -> Path:
        return self.state_dir / "plan.db"

    @property
    def steps_db(self) -> Path:
        return self.state_dir / "steps.db"

    @property
    def instructions_file(self) -> Path:
        return self.state_dir / "instructions.md"

    @property
    def canonical_uploads_dir(self) -> Path:
        return self.state_dir / "uploads"

    def ensure(self) -> None:
        self.state_dir.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.state_dir.mkdir(mode=0o700, exist_ok=True)


def resolve_project_state_layout(workspace_dir: Path, *, chats_worker: bool = False) -> StateLayout:
    config = user_config_dir().resolve()
    workspace = workspace_dir.resolve()
    if chats_worker or workspace == config / "scratch":
        return StateLayout(config / "project-state" / "scratch-legacy")
    return StateLayout(
        config / "project-state" / "projects" / project_id_for_path(_linked_worktree_root(workspace))
    )


def backup_sqlite(source: Path, destination: Path) -> None:
    """Publish a private, consistent backup, including committed WAL pages."""
    with NamedTemporaryFile(dir=destination.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        with (
            closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=10)) as src,
            closing(sqlite3.connect(temporary)) as dst,
        ):
            dst.execute("PRAGMA journal_mode=DELETE")
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
        temporary.chmod(0o600)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def migrate_legacy_dbs(workspace_dir: Path, layout: StateLayout) -> None:
    """Migrate legacy databases once, serializing concurrent entry points on POSIX."""
    layout.ensure()
    pairs = [
        (workspace_dir / ".agent-memory.db", layout.memory_db),
        (workspace_dir / ".agent-plan.db", layout.plan_db),
        (workspace_dir / ".agent-steps.db", layout.steps_db),
    ]
    if not any(src.is_file() and not dst.exists() for src, dst in pairs):
        return
    with os.fdopen(os.open(layout.state_dir / ".migrate.lock", os.O_CREAT | os.O_RDWR, 0o600)) as lock:
        if os.name == "posix":
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        for src, dst in pairs:
            if not src.is_file() or dst.exists():
                continue
            backup_sqlite(src.resolve(), dst)
            for path in (src, Path(f"{src}-wal"), Path(f"{src}-shm")):
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning("Could not remove migrated SQLite file %s: %s", path, exc)
