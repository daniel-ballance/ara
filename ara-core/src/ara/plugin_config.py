"""Layered `[plugins.<name>]` TOML config reader/writer outside `AraSettings`.

Kept as a stdlib-only leaf module (with lazily imported `tomlkit` for writes)
so `ara-core`, `ara-tui --url`, `ara-web` asset discovery, and `ara pkg` can
read plugin enablement and configuration without importing `pydantic_ai` or
allowing a malformed plugin table to break `get_settings()`.
"""

from __future__ import annotations

import os
import tempfile
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ara.settings import user_config_dir


def _read_plugins_table(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    raw = data.get("plugins")
    return dict(raw) if isinstance(raw, dict) else {}


def read_plugin_configs(
    project_dir: Path | None = None,
    *,
    trusted: bool = False,
) -> dict[str, Any]:
    """Load layered `[plugins.*]` tables from user `config.toml` and (when trusted) `<project>/.ara.toml`.

    Untrusted project `.ara.toml` files are intentionally ignored so a cloned
    repository cannot disable user plugins or inject configuration into them.
    """
    merged = _read_plugins_table(user_config_dir() / "config.toml")
    if project_dir is not None and trusted:
        proj_plugins = _read_plugins_table(project_dir.resolve() / ".ara.toml")
        for name, entry in proj_plugins.items():
            prev = merged.get(name)
            if isinstance(prev, dict) and isinstance(entry, dict):
                merged[name] = {**prev, **entry}
            else:
                merged[name] = entry
    return merged


def is_plugin_enabled(name: str, configs: Mapping[str, Any]) -> bool:
    """Return True if plugin `name` is enabled (`enabled` defaults to True; non-bool fails closed)."""
    if name not in configs:
        return True
    entry = configs[name]
    if not isinstance(entry, Mapping):
        return False
    enabled = entry.get("enabled", True)
    return enabled is True


def plugin_raw_config(name: str, configs: Mapping[str, Any]) -> dict[str, Any]:
    """Return `[plugins.<name>]` config fields with the reserved `enabled` key stripped."""
    entry = configs.get(name)
    if not isinstance(entry, Mapping):
        return {}
    return {str(k): v for k, v in entry.items() if k != "enabled"}


def set_plugin_enabled(
    name: str,
    enabled: bool,
    *,
    project_dir: Path | None = None,
    workspace_scope: bool = False,
) -> tuple[Path, str | None]:
    """Persist `[plugins.<name>].enabled` in user `config.toml` or `<project>/.ara.toml`.

    Returns `(written_path, warning)` where `warning` notes if a project `.ara.toml`
    still overrides the user-level setting.
    """
    import tomlkit

    if workspace_scope:
        if project_dir is None:
            raise ValueError("workspace_scope=True requires project_dir")
        target = project_dir.resolve() / ".ara.toml"
    else:
        target = user_config_dir() / "config.toml"

    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file():
        doc = tomlkit.parse(target.read_text(encoding="utf-8"))
    else:
        doc = tomlkit.document()

    plugins_tbl = doc.get("plugins")
    if not isinstance(plugins_tbl, dict):
        plugins_tbl = tomlkit.table(is_super_table=True)
        doc["plugins"] = plugins_tbl

    entry = plugins_tbl.get(name)
    if not isinstance(entry, dict):
        entry = tomlkit.table()
        plugins_tbl[name] = entry
    entry["enabled"] = bool(enabled)

    rendered = tomlkit.dumps(doc).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.stem}-", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(rendered)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    warning: str | None = None
    if not workspace_scope and project_dir is not None:
        proj_tbl = _read_plugins_table(project_dir.resolve() / ".ara.toml")
        proj_entry = proj_tbl.get(name)
        if isinstance(proj_entry, dict) and "enabled" in proj_entry and proj_entry["enabled"] is not enabled:
            warning = (
                f"{project_dir.resolve() / '.ara.toml'} overrides [plugins.{name}].enabled "
                f"with {proj_entry['enabled']!r} when workspace is trusted."
            )
    return target, warning
