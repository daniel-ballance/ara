"""Persistent multi-project registry + Scratch ("not a project") management.

Stores registered workspaces in `~/.config/ara/projects.json` with atomic `0600`
writes so `ara serve` Hub mode and `ara-web` can operate concurrent sessions
across multiple repositories plus an always-available Scratch workspace.
"""

from __future__ import annotations

import hashlib
import os
import time
from functools import wraps
from pathlib import Path
from threading import RLock
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from ara.settings import user_config_dir
from ara.state_paths import _slugify as _slugify, project_id_for_path as project_id_for_path

SCRATCH_PROJECT_ID = "scratch"

_PROJECT_COLORS: tuple[str, ...] = (
    "blue",
    "emerald",
    "amber",
    "violet",
    "rose",
    "cyan",
    "orange",
    "indigo",
)


def _color_for_id(project_id: str) -> str:
    idx = int(hashlib.sha256(project_id.encode("utf-8")).hexdigest()[:4], 16)
    return _PROJECT_COLORS[idx % len(_PROJECT_COLORS)]


def default_scratch_dir() -> Path:
    """Return `~/.config/ara/scratch/` (creating it with `0700` permissions if absent)."""
    scratch = (user_config_dir() / "scratch").resolve()
    scratch.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(scratch, 0o700)
    except OSError:
        pass
    return scratch


class Project(BaseModel):
    """One workspace registered with the Ara multi-project Hub."""

    id: str
    name: str
    path: str
    agent: str = "ara"
    mode: Literal["code", "chat"] = "code"
    is_managed_dir: bool = False
    is_scratch: bool = False
    is_primary: bool = False
    color: str = "blue"
    git_branch: str | None = None
    added_at: float = Field(default_factory=time.time)
    last_opened_at: float = Field(default_factory=time.time)


class _RegistryFile(BaseModel):
    version: int = 1
    projects: list[Project] = Field(default_factory=list)


class ProjectModeConflict(ValueError):
    pass


def _serialized(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return locked


class ProjectRegistry:
    """Atomic `0600` JSON store for registered Ara projects + built-in Scratch."""

    def __init__(
        self,
        registry_path: Path | None = None,
        *,
        scratch_dir: Path | None = None,
    ) -> None:
        self._lock = RLock()
        self._path = (
            registry_path.expanduser().resolve()
            if registry_path is not None
            else (user_config_dir() / "projects.json").resolve()
        )
        self._scratch_dir = (
            scratch_dir.expanduser().resolve() if scratch_dir is not None else None
        )

    @property
    def registry_path(self) -> Path:
        return self._path

    @property
    def scratch_dir(self) -> Path:
        if self._scratch_dir is not None:
            self._scratch_dir.mkdir(parents=True, exist_ok=True)
            return self._scratch_dir
        return default_scratch_dir()

    def scratch_project(self) -> Project:
        return Project(
            id=SCRATCH_PROJECT_ID,
            name="Chats",
            mode="chat",
            path=str(self.scratch_dir),
            agent="py",
            is_scratch=True,
            is_primary=False,
            color="amber",
            git_branch=None,
        )

    def _read_all(self) -> list[Project]:
        if not self._path.is_file():
            return []
        try:
            raw = self._path.read_text(encoding="utf-8")
            parsed = _RegistryFile.model_validate_json(raw)
            return [p for p in parsed.projects if not p.is_scratch and p.id != SCRATCH_PROJECT_ID]
        except Exception:
            return []

    def _write_all(self, projects: list[Project]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = _RegistryFile(
            projects=[p for p in projects if not p.is_scratch and p.id != SCRATCH_PROJECT_ID]
        ).model_dump_json(indent=2)
        tmp = self._path.with_suffix(f".{uuid4().hex[:8]}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.write("\n")
            os.replace(tmp, self._path)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def _hydrate_git(self, proj: Project, *, primary_id: str | None = None) -> Project:
        from ara.core.server import _resolve_git_metadata

        p = Path(proj.path)
        branch: str | None = None
        if proj.mode == "code" and not proj.is_scratch and p.is_dir():
            _name, branch = _resolve_git_metadata(p)
        return proj.model_copy(
            update={
                "git_branch": branch,
                "is_primary": (proj.id == primary_id) if primary_id is not None else proj.is_primary,
            }
        )

    @_serialized
    def ensure_workspace(
        self,
        workspace_dir: Path,
        *,
        name: str | None = None,
        agent: str = "ara",
    ) -> Project:
        """Ensure `workspace_dir` is registered and return its `Project` record."""
        resolved = workspace_dir.expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"Workspace directory does not exist: {resolved}")
        projects = self._read_all()
        for idx, existing in enumerate(projects):
            if Path(existing.path).resolve() == resolved:
                updated = existing.model_copy(update={"last_opened_at": time.time()})
                projects[idx] = updated
                self._write_all(projects)
                return self._hydrate_git(updated, primary_id=updated.id)

        from ara.core.server import _resolve_git_metadata

        ws_name, branch = _resolve_git_metadata(resolved)
        pid = project_id_for_path(resolved)
        proj = Project(
            id=pid,
            name=(name.strip() if name and name.strip() else ws_name),
            path=str(resolved),
            agent=agent,
            is_scratch=False,
            is_primary=True,
            color=_color_for_id(pid),
            git_branch=branch,
        )
        projects.append(proj)
        self._write_all(projects)
        return proj

    def list(self, *, primary_id: str | None = None) -> list[Project]:
        """Return `[Scratch, ...registered_projects]` with fresh git branch metadata."""
        saved = self._read_all()
        hydrated = [self._hydrate_git(p, primary_id=primary_id) for p in saved]
        # Primary workspace first after Scratch, then most recently opened.
        hydrated.sort(key=lambda p: (not p.is_primary, -p.last_opened_at, p.name.lower()))
        return [self.scratch_project(), *hydrated]

    def mode_for_workspace(self, workspace: Path) -> Literal["code", "chat"]:
        project_id = project_id_for_path(workspace)
        return next((p.mode for p in self._read_all() if p.id == project_id), "code")

    def get(self, project_id: str, *, primary_id: str | None = None) -> Project | None:
        if project_id == SCRATCH_PROJECT_ID:
            return self.scratch_project()
        for proj in self._read_all():
            if proj.id == project_id:
                return self._hydrate_git(proj, primary_id=primary_id)
        return None

    @_serialized
    def add(
        self,
        raw_path: str,
        *,
        name: str | None = None,
        agent: str = "ara",
        mode: Literal["code", "chat"] = "code",
        is_managed_dir: bool = False,
    ) -> Project:
        resolved = Path(raw_path).expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"Directory does not exist: {resolved}")
        projects = self._read_all()
        for idx, existing in enumerate(projects):
            if Path(existing.path).resolve() == resolved:
                if existing.mode != mode:
                    raise ProjectModeConflict(f"Workspace is already registered as a {existing.mode} project.")
                updates: dict[str, Any] = {"last_opened_at": time.time()}
                if name and name.strip():
                    updates["name"] = name.strip()
                if agent and agent.strip():
                    updates["agent"] = agent.strip()
                updated = existing.model_copy(update=updates)
                projects[idx] = updated
                self._write_all(projects)
                return self._hydrate_git(updated)

        from ara.core.server import _resolve_git_metadata

        ws_name, branch = _resolve_git_metadata(resolved) if mode == "code" else (resolved.name, None)
        pid = project_id_for_path(resolved)
        proj = Project(
            id=pid,
            name=(name.strip() if name and name.strip() else ws_name),
            path=str(resolved),
            agent=agent.strip() if agent and agent.strip() else "ara",
            mode=mode,
            is_managed_dir=is_managed_dir,
            is_scratch=False,
            is_primary=False,
            color=_color_for_id(pid),
            git_branch=branch,
        )
        projects.append(proj)
        self._write_all(projects)
        return proj

    @_serialized
    def update(
        self,
        project_id: str,
        *,
        name: str | None = None,
        agent: str | None = None,
        color: str | None = None,
    ) -> Project:
        if project_id == SCRATCH_PROJECT_ID:
            raise ValueError("Cannot modify built-in Scratch project.")
        projects = self._read_all()
        for idx, existing in enumerate(projects):
            if existing.id == project_id:
                updates: dict[str, Any] = {}
                if name is not None and name.strip():
                    updates["name"] = name.strip()
                if agent is not None and agent.strip():
                    updates["agent"] = agent.strip()
                if color is not None and color.strip():
                    updates["color"] = color.strip()
                updated = existing.model_copy(update=updates)
                projects[idx] = updated
                self._write_all(projects)
                return self._hydrate_git(updated)
        raise FileNotFoundError(f"Project not found: {project_id}")

    @_serialized
    def remove(self, project_id: str, *, primary_id: str | None = None) -> bool:
        if project_id == SCRATCH_PROJECT_ID:
            raise ValueError("Cannot remove built-in Scratch workspace.")
        if primary_id and project_id == primary_id:
            raise ValueError("Cannot remove the primary workspace of the running Hub.")
        projects = self._read_all()
        remaining = [p for p in projects if p.id != project_id]
        if len(remaining) == len(projects):
            return False
        self._write_all(remaining)
        return True


def browse_directories(raw_path: str | None = None, *, limit: int = 200) -> dict[str, Any]:
    """List subdirectories of `raw_path` (defaulting to `$HOME`) for the Add Project picker."""
    target = (
        Path(raw_path).expanduser().resolve()
        if raw_path and raw_path.strip()
        else Path.home().resolve()
    )
    if not target.exists():
        raise FileNotFoundError(f"Path does not exist: {target}")
    if not target.is_dir():
        target = target.parent

    entries: list[dict[str, Any]] = []
    try:
        children = sorted(target.iterdir(), key=lambda p: p.name.lower())
    except PermissionError as exc:
        raise PermissionError(f"Permission denied: {target}") from exc

    for child in children:
        if child.name.startswith("."):
            continue
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        is_git = (child / ".git").exists()
        entries.append(
            {
                "name": child.name,
                "path": str(child),
                "isGit": is_git,
            }
        )
        if len(entries) >= limit:
            break

    parent = str(target.parent) if target.parent != target else None
    return {
        "path": str(target),
        "parent": parent,
        "isGit": (target / ".git").exists(),
        "entries": entries,
    }


async def create_project(
    registry: ProjectRegistry,
    *,
    path: str | None,
    name: str | None,
    mode: Literal["code", "chat"],
    agent: str,
    create_dir: bool,
    git_init: bool,
) -> Project:
    """Create and register a project, undoing directory creation on failure."""
    import asyncio
    import shutil

    from ara.packages import discover_agent_specs

    raw_path = (path or "").strip()
    managed = mode == "chat" and not raw_path
    config = user_config_dir().resolve()
    if managed:
        if not name or not name.strip():
            raise ValueError("A name is required for managed chat projects.")
        if git_init:
            raise ValueError("git_init is only supported for new code projects.")
        resolved = config / "projects" / f"{_slugify(name)}-{uuid4().hex[:8]}"
    else:
        if not raw_path:
            raise ValueError("Path is required for code projects.")
        resolved = Path(raw_path).expanduser().resolve()
        if resolved.is_relative_to(config):
            raise ValueError("Cannot register a project inside Ara's config directory.")

    existing = resolved.is_dir()
    if agent not in discover_agent_specs(resolved if existing else None):
        raise ValueError(f"Unknown or untrusted agent: {agent}")
    if resolved.exists() and not existing:
        raise ValueError("Path is not a directory.")
    if existing and git_init:
        raise ValueError("git_init is only allowed when creating a new directory.")
    if not existing and not (managed or create_dir):
        raise ValueError("Directory does not exist. Set create_dir=true to create it.")
    if git_init and mode != "code":
        raise ValueError("git_init is only supported for code projects.")

    created: list[Path] = []
    try:
        if managed:
            resolved.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if resolved.parent.resolve() != resolved.parent:
                raise ValueError("Managed project directory must be inside Ara's config directory.")
            resolved.mkdir(mode=0o700)
            created.append(resolved)
        elif not existing:
            missing = [resolved]
            while not missing[-1].parent.exists():
                missing.append(missing[-1].parent)
            for directory in reversed(missing):
                try:
                    directory.mkdir()
                    created.append(directory)
                except FileExistsError:
                    if directory == resolved or not directory.is_dir():
                        raise
        if git_init:
            git_overrides = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_INDEX_FILE"}
            proc = await asyncio.create_subprocess_exec(
                "git", "init", cwd=resolved,
                env={key: value for key, value in os.environ.items() if key not in git_overrides},
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
            except BaseException:
                if proc.returncode is None:
                    proc.kill()
                await proc.communicate()
                raise
            if proc.returncode:
                raise ValueError(f"git init failed: {stderr.decode(errors='replace').strip()}")
        return registry.add(str(resolved), name=name, agent=agent, mode=mode, is_managed_dir=managed)
    except BaseException:
        if resolved in created and git_init:
            shutil.rmtree(resolved / ".git", ignore_errors=True)
        for directory in reversed(created):
            try:
                directory.rmdir()
            except OSError:
                pass
        raise
