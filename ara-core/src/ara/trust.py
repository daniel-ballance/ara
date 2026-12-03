"""Operator-owned workspace trust for project-local executable surfaces.

Trust authority comes ONLY from operator-controlled sources:
  1. Process environment (`ARA_TRUST_PROJECT=1`, blocked from workspace `.env`)
  2. Per-user config (`~/.config/ara/config.toml` -> `trust_project = true`)
  3. Per-user approval store (`<config_dir>/trusted_workspaces.json`, atomic `0600`)

Project-local `.ara.toml` and `.env` can NEVER grant trust.

Legacy MCP-only approvals (`trusted_mcp.json`, `ARA_TRUST_PROJECT_MCP=1`, or
`trust_project_mcp = true` in user `config.toml`) remain strictly scoped to
`.mcp.json` and NEVER auto-upgrade to full Python/TUI/Web code execution.
"""

from __future__ import annotations

import os
import tempfile
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from pydantic_core import from_json, to_json

from ara.settings import user_config_dir

_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _env_flag(name: str) -> bool:
    raw = os.environ.get(name)
    return raw is not None and raw.strip().lower() in _TRUTHY


def _read_user_toml_bool(key: str) -> bool:
    """Read a top-level boolean from per-user `config.toml` ONLY (never `.ara.toml`)."""
    cfg_path = user_config_dir() / "config.toml"
    if not cfg_path.is_file():
        return False
    try:
        data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    val = data.get(key)
    return val is True


def _trusted_workspaces_path() -> Path:
    return user_config_dir() / "trusted_workspaces.json"


def _legacy_trusted_mcp_path() -> Path:
    return user_config_dir() / "trusted_mcp.json"


@contextmanager
def _file_lock(lock_path: Path) -> Iterator[None]:
    """Best-effort advisory lock for concurrent Hub worker trust file updates."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        yield
    finally:
        try:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
        except (ImportError, OSError):
            pass
        os.close(fd)


def _read_path_list(path: Path) -> list[str]:
    if not path.is_file():
        return []
    try:
        raw = from_json(path.read_bytes())
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    return [str(item) for item in raw if isinstance(item, str) and item.strip()]


def _write_path_list_atomic(path: Path, entries: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(to_json(entries))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def trusted_workspaces() -> list[str]:
    """Return all workspace paths recorded in `trusted_workspaces.json`."""
    return _read_path_list(_trusted_workspaces_path())


def is_workspace_trusted(workspace_dir: Path) -> bool:
    """Return True if full project-local executable surfaces are approved for `workspace_dir`."""
    if _env_flag("ARA_TRUST_PROJECT") or _read_user_toml_bool("trust_project"):
        return True
    resolved = str(workspace_dir.resolve())
    return resolved in set(trusted_workspaces())


def trust_workspace(workspace_dir: Path) -> Path:
    """Persist operator approval for `workspace_dir` in `trusted_workspaces.json`."""
    resolved = str(workspace_dir.resolve())
    store = _trusted_workspaces_path()
    with _file_lock(store.with_suffix(".lock")):
        entries = _read_path_list(store)
        if resolved not in entries:
            entries.append(resolved)
            _write_path_list_atomic(store, entries)
    return store


def revoke_workspace_trust(workspace_dir: Path) -> bool:
    """Remove `workspace_dir` from `trusted_workspaces.json` (and legacy `trusted_mcp.json`)."""
    resolved = str(workspace_dir.resolve())
    removed = False
    for store in (_trusted_workspaces_path(), _legacy_trusted_mcp_path()):
        if not store.is_file():
            continue
        with _file_lock(store.with_suffix(".lock")):
            entries = _read_path_list(store)
            kept = [item for item in entries if item != resolved]
            if len(kept) != len(entries):
                _write_path_list_atomic(store, kept)
                removed = True
    return removed


def is_project_mcp_trusted(workspace_dir: Path) -> bool:
    """Return True if `<workspace>/.mcp.json` is trusted (full trust OR legacy MCP-only trust)."""
    if is_workspace_trusted(workspace_dir):
        return True
    if _env_flag("ARA_TRUST_PROJECT_MCP") or _read_user_toml_bool("trust_project_mcp"):
        return True
    resolved = str(workspace_dir.resolve())
    return resolved in set(_read_path_list(_legacy_trusted_mcp_path()))


def trust_project_mcp(workspace_dir: Path) -> Path:
    """Persist MCP-only approval for `<workspace>/.mcp.json` in `trusted_mcp.json`."""
    resolved = str(workspace_dir.resolve())
    store = _legacy_trusted_mcp_path()
    with _file_lock(store.with_suffix(".lock")):
        entries = _read_path_list(store)
        if resolved not in entries:
            entries.append(resolved)
            _write_path_list_atomic(store, entries)
    return store


def discover_untrusted_project_items(workspace_dir: Path) -> list[str]:
    """Return relative descriptions of project-local executable/config items currently gated by trust."""
    root = workspace_dir.resolve()
    if is_workspace_trusted(root):
        return []

    items: list[str] = []

    mcp_file = root / ".mcp.json"
    if mcp_file.is_file() and not is_project_mcp_trusted(root):
        try:
            raw = from_json(mcp_file.read_bytes())
            servers = raw.get("mcpServers") if isinstance(raw, dict) else None
            if isinstance(servers, dict) and any(
                isinstance(v, dict) and not v.get("disabled") for v in servers.values()
            ):
                items.append(".mcp.json")
        except Exception:
            pass

    for rel_dir, patterns in (
        (".ara/plugins", ("*.py",)),
        (".ara/agents", ("*.yaml", "*.yml")),
        (".ara/tui", ("*.py", "*.tcss")),
        (".ara/web", ("*.js", "*.mjs", "*.css")),
    ):
        directory = root / rel_dir
        if not directory.is_dir():
            continue
        for pat in patterns:
            for path in sorted(directory.glob(pat)):
                if path.name.startswith("_"):
                    continue
                items.append(path.relative_to(root).as_posix())

    ara_toml = root / ".ara.toml"
    if ara_toml.is_file():
        try:
            data = tomllib.loads(ara_toml.read_text(encoding="utf-8"))
            if isinstance(data.get("plugins"), dict) and data["plugins"]:
                items.append(".ara.toml [plugins]")
        except Exception:
            pass

    return items
