"""Ara-managed `uv` package overlay, import-free resource discovery, and agent resolution.

Leaf module: stdlib + lazy `tomlkit` (on overlay writes only). Never imports
`pydantic_ai`, `textual`, `fastmcp`, or `ara.core` at module import time so CLI
cold start and remote `--url` TUI remain fast and isolated.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import json
import os
import re
import site
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from ara.plugin_config import is_plugin_enabled, read_plugin_configs
from ara.settings import user_config_dir
from ara.trust import is_workspace_trusted

BUILTIN_AGENTS_DIR: Path = Path(__file__).parent / "agents"
BUILTIN_AGENT_NAMES: frozenset[str] = frozenset({"ara", "py", "review"})
_WORKSPACE_HOST_DISTS: frozenset[str] = frozenset({"ara-core", "ara-tui", "ara-mcp"})
_ACTIVATED_SITE_PACKAGES: set[str] = set()
_REQ_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _no_overlay_enabled() -> bool:
    raw = os.environ.get("ARA_NO_OVERLAY", "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    cfg_path = user_config_dir() / "config.toml"
    if cfg_path.is_file():
        try:
            data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
            if data.get("no_overlay") is True:
                return True
        except Exception:
            pass
    return False


def overlay_dir() -> Path:
    return user_config_dir() / "overlay"


def overlay_venv_dir() -> Path:
    return overlay_dir() / ".venv"


def overlay_pyproject_path() -> Path:
    return overlay_dir() / "pyproject.toml"


def overlay_site_packages(venv_dir: Path | None = None) -> Path:
    venv = venv_dir or overlay_venv_dir()
    purelib = sysconfig.get_path("purelib", vars={"base": str(venv), "platbase": str(venv)})
    return Path(purelib)


def _overlay_python_version(venv_dir: Path) -> tuple[int, int] | None:
    cfg = venv_dir / "pyvenv.cfg"
    if not cfg.is_file():
        return None
    try:
        for line in cfg.read_text(encoding="utf-8").splitlines():
            if "=" not in line:
                continue
            key, val = (p.strip() for p in line.split("=", 1))
            if key in ("version_info", "version"):
                parts = val.split(".")
                if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                    return int(parts[0]), int(parts[1])
    except OSError:
        return None
    return None


def activate_overlay() -> bool:
    """Attach `<config_dir>/overlay/.venv` site-packages AFTER host `sys.path` entries.

    Idempotent and never latches a miss: if the overlay does not exist yet at
    process startup, a subsequent `ara pkg install` + `/reload` will discover
    and activate it cleanly.
    """
    if _no_overlay_enabled():
        return False
    venv = overlay_venv_dir()
    sp = overlay_site_packages(venv)
    if not sp.is_dir():
        return False

    py_ver = _overlay_python_version(venv)
    if py_ver is not None and py_ver != sys.version_info[:2]:
        return False

    resolved = str(sp.resolve())
    if resolved in _ACTIVATED_SITE_PACKAGES:
        importlib.invalidate_caches()
        return True

    before = list(sys.path)
    before_set = set(before)
    site.addsitedir(resolved)
    added = [p for p in sys.path if p not in before_set]
    # Keep host paths strictly ahead of overlay paths so host packages always win.
    sys.path[:] = [*before, *added]
    _ACTIVATED_SITE_PACKAGES.add(resolved)
    importlib.invalidate_caches()
    return True


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _dist_is_editable_or_local(dist: importlib.metadata.Distribution) -> bool:
    raw = dist.read_text("direct_url.json")
    if not raw:
        return False
    try:
        data = json.loads(raw)
    except Exception:
        return False
    url = str(data.get("url") or "")
    dir_info = data.get("dir_info")
    if isinstance(dir_info, dict) and dir_info.get("editable"):
        return True
    return url.startswith("file://")


def _host_distribution_lists() -> tuple[list[str], list[str], list[str]]:
    """Return `(constraints, exclude_names, no_install_names)` for current host dists."""
    ov_root = overlay_dir().resolve()
    constraints: dict[str, str] = {}
    excludes: set[str] = set(_WORKSPACE_HOST_DISTS)
    no_install: set[str] = set(_WORKSPACE_HOST_DISTS)

    for dist in importlib.metadata.distributions():
        raw_name = dist.metadata.get("Name")
        if not raw_name:
            continue
        dist_path = getattr(dist, "_path", None)
        if dist_path is not None and _is_inside(Path(dist_path), ov_root):
            continue
        norm = _normalize_dist_name(raw_name)
        no_install.add(norm)
        if norm in _WORKSPACE_HOST_DISTS or _dist_is_editable_or_local(dist):
            excludes.add(norm)
        elif dist.version:
            constraints[norm] = f"{norm}=={dist.version}"

    return sorted(constraints.values()), sorted(excludes), sorted(no_install)


def _ensure_overlay_pyproject() -> tuple[list[str], Path]:
    """Create or update `<config_dir>/overlay/pyproject.toml` in place via lazy `tomlkit`."""
    import tomlkit

    ov = overlay_dir()
    ov.mkdir(parents=True, exist_ok=True)
    pyproject = ov / "pyproject.toml"
    constraints, excludes, no_install = _host_distribution_lists()

    if pyproject.is_file():
        doc = tomlkit.parse(pyproject.read_text(encoding="utf-8"))
    else:
        doc = tomlkit.document()
        project = tomlkit.table()
        project["name"] = "ara-overlay"
        project["version"] = "0.0.0"
        project["requires-python"] = f">={sys.version_info.major}.{sys.version_info.minor}"
        project["dependencies"] = tomlkit.array()
        doc["project"] = project

    tool = doc.get("tool")
    if tool is None:
        tool = tomlkit.table(is_super_table=True)
        doc["tool"] = tool
    uv_tbl = tool.get("uv")
    if uv_tbl is None:
        uv_tbl = tomlkit.table()
        tool["uv"] = uv_tbl

    # Preserve `[tool.uv.sources]` written by `uv add` for path/git installs!
    uv_tbl["package"] = False
    uv_tbl["constraint-dependencies"] = constraints
    uv_tbl["exclude-dependencies"] = excludes

    # Atomic write via unique temp file in same directory.
    fd, tmp_name = tempfile.mkstemp(prefix=".pyproject-", suffix=".tmp", dir=str(ov))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(tomlkit.dumps(doc))
        os.replace(tmp_name, pyproject)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    return no_install, ov


def _uv_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    env.pop("VIRTUAL_ENV", None)
    return env


def _resolve_local_spec(spec: str, cwd: Path) -> str:
    stripped = spec.strip()
    if not stripped:
        return stripped
    # Direct path prefixes (`./`, `../`, `/`, `~`) or existing relative path/wheel/dir.
    if stripped.startswith(("./", "../", "/", "~")):
        candidate = Path(stripped).expanduser()
        if not candidate.is_absolute():
            candidate = cwd / candidate
        return str(candidate.resolve())
    rel = cwd / stripped
    if rel.exists():
        return str(rel.resolve())
    return stripped


@dataclass
class PackageCommandResult:
    ok: bool
    command: list[str]
    returncode: int
    stdout: str = ""
    stderr: str = ""


def _run_uv(args: list[str]) -> PackageCommandResult:
    cmd = ["uv", *args]
    proc = subprocess.run(
        cmd,
        env=_uv_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    return PackageCommandResult(
        ok=proc.returncode == 0,
        command=cmd,
        returncode=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
    )


def _no_install_flags(no_install: list[str]) -> list[str]:
    flags: list[str] = []
    for name in no_install:
        flags.extend(["--no-install-package", name])
    return flags


def install_package(
    spec: str,
    *,
    editable: bool = False,
    cwd: Path | None = None,
    offline: bool = False,
    extra_uv_args: list[str] | None = None,
) -> PackageCommandResult:
    """Install a Python package into `<config_dir>/overlay/` via `uv add`."""
    caller_cwd = (cwd or Path.cwd()).resolve()
    resolved_spec = _resolve_local_spec(spec, caller_cwd)
    no_install, ov = _ensure_overlay_pyproject()

    args = [
        "add",
        "--project",
        str(ov),
        "--python",
        sys.executable,
        *_no_install_flags(no_install),
    ]
    if offline:
        args.append("--offline")
    if editable:
        args.append("--editable")
    if extra_uv_args:
        args.extend(extra_uv_args)
    args.append(resolved_spec)

    res = _run_uv(args)
    if res.ok:
        activate_overlay()
    return res


def remove_package(
    name: str,
    *,
    offline: bool = False,
) -> PackageCommandResult:
    """Remove a package from `<config_dir>/overlay/` (two-step `uv remove --no-sync` + `uv sync`)."""
    no_install, ov = _ensure_overlay_pyproject()
    rm_args = ["remove", "--no-sync", "--project", str(ov), name]
    res1 = _run_uv(rm_args)
    if not res1.ok:
        return res1

    sync_args = [
        "sync",
        "--project",
        str(ov),
        "--python",
        sys.executable,
        *_no_install_flags(no_install),
    ]
    if offline:
        sync_args.append("--offline")
    res2 = _run_uv(sync_args)
    if res2.ok:
        importlib.invalidate_caches()
    return PackageCommandResult(
        ok=res2.ok,
        command=res2.command,
        returncode=res2.returncode,
        stdout=(res1.stdout + "\n" + res2.stdout).strip(),
        stderr=(res1.stderr + "\n" + res2.stderr).strip(),
    )


def update_package(
    name: str | None = None,
    *,
    offline: bool = False,
    extra_uv_args: list[str] | None = None,
) -> PackageCommandResult:
    """Upgrade one or all overlay packages (two-step `uv lock --upgrade` + `uv sync`)."""
    no_install, ov = _ensure_overlay_pyproject()
    lock_args = ["lock", "--project", str(ov), "--python", sys.executable]
    if name:
        lock_args.extend(["--upgrade-package", name])
    else:
        lock_args.append("--upgrade")
    if offline:
        lock_args.append("--offline")
    if extra_uv_args:
        lock_args.extend(extra_uv_args)
    res1 = _run_uv(lock_args)
    if not res1.ok:
        return res1

    sync_args = [
        "sync",
        "--project",
        str(ov),
        "--python",
        sys.executable,
        *_no_install_flags(no_install),
    ]
    if offline:
        sync_args.append("--offline")
    if extra_uv_args:
        sync_args.extend(extra_uv_args)
    res2 = _run_uv(sync_args)
    if res2.ok:
        importlib.invalidate_caches()
    return PackageCommandResult(
        ok=res2.ok,
        command=res2.command,
        returncode=res2.returncode,
        stdout=(res1.stdout + "\n" + res2.stdout).strip(),
        stderr=(res1.stderr + "\n" + res2.stderr).strip(),
    )


# ── Import-Free `ara.resources` Discovery ────────────────────────────────────


def _direct_url_dir(dist: importlib.metadata.Distribution) -> Path | None:
    raw = dist.read_text("direct_url.json")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except Exception:
        return None
    url = str(data.get("url") or "")
    if not url.startswith("file://"):
        return None
    parsed = urlparse(url)
    path = Path(unquote(parsed.path))
    return path if path.is_dir() else None


def _resolve_resource_package_root(
    ep: importlib.metadata.EntryPoint,
) -> Path | None:
    """Resolve an `ara.resources` top-level package directory WITHOUT importing any code."""
    top_pkg = ep.value.strip()
    # Strict dot-free top-level package name (never execute parent packages).
    if not top_pkg or "." in top_pkg or ":" in top_pkg or not top_pkg.isidentifier():
        return None

    dist = ep.dist
    if dist is not None:
        # 1. Editable / direct_url.json directory layout (`<dir>/<pkg>` or `<dir>/src/<pkg>`).
        src_root = _direct_url_dir(dist)
        if src_root is not None:
            for cand in (src_root / top_pkg, src_root / "src" / top_pkg):
                if cand.is_dir():
                    return cand

        # 2. Wheel / installed dist files (`dist.locate_file(...)` without importing).
        try:
            located = Path(str(dist.locate_file(top_pkg)))
            if located.is_dir():
                return located
        except Exception:
            pass

    # 3. Dot-free `find_spec` (safe: never imports package `__init__.py` when dot-free).
    try:
        spec = importlib.util.find_spec(top_pkg)
    except Exception:
        spec = None
    if spec is not None and spec.submodule_search_locations:
        for loc in spec.submodule_search_locations:
            cand = Path(loc)
            if cand.is_dir():
                return cand
    return None


def discover_resource_subdirs(
    subdir: str,
    *,
    workspace_dir: Path | None = None,
) -> list[tuple[str, Path]]:
    """Return `[(entry_point_name, dir_path), ...]` for enabled `ara.resources` packages."""
    activate_overlay()
    trusted = is_workspace_trusted(workspace_dir) if workspace_dir is not None else False
    configs = read_plugin_configs(workspace_dir, trusted=trusted)
    found: list[tuple[str, Path]] = []
    seen_dirs: set[Path] = set()

    for ep in importlib.metadata.entry_points(group="ara.resources"):
        if not is_plugin_enabled(ep.name, configs):
            continue
        root = _resolve_resource_package_root(ep)
        if root is None:
            continue
        target = (root / subdir).resolve()
        if not target.is_dir() or not _is_inside(target, root):
            continue
        if target in seen_dirs:
            continue
        seen_dirs.add(target)
        found.append((ep.name, target))
    return found


# ── Unified Agent Spec Discovery ─────────────────────────────────────────────


@dataclass(frozen=True)
class AgentSpecEntry:
    name: str
    path: Path
    source: str  # "builtin" | "workspace" | "user" | "pkg:<name>"


def discover_agent_specs(
    workspace_dir: Path | None = None,
    *,
    include_packages: bool = True,
) -> dict[str, AgentSpecEntry]:
    """Discover all available agent YAML specs with strict security precedence.

    Built-ins (`ara`, `py`, `review`) are NEVER shadowable.
    For non-builtins: trusted workspace `.ara/agents/` > `~/.ara/agents/` > packages.
    """
    specs: dict[str, AgentSpecEntry] = {}

    # 1. Built-ins always win and cannot be shadowed.
    if BUILTIN_AGENTS_DIR.is_dir():
        for path in sorted(BUILTIN_AGENTS_DIR.glob("*.yaml")):
            specs[path.stem] = AgentSpecEntry(name=path.stem, path=path.resolve(), source="builtin")

    def _scan_dir(directory: Path, source: str) -> None:
        if not directory.is_dir():
            return
        for path in sorted(directory.glob("*.yaml")):
            stem = path.stem
            if stem.startswith("_") or stem in BUILTIN_AGENT_NAMES or stem in specs:
                continue
            specs[stem] = AgentSpecEntry(name=stem, path=path.resolve(), source=source)

    # 2. Workspace `.ara/agents/` ONLY when workspace is trusted.
    if workspace_dir is not None and is_workspace_trusted(workspace_dir):
        _scan_dir(workspace_dir.resolve() / ".ara" / "agents", "workspace")

    # 3. User `~/.ara/agents/`.
    _scan_dir(Path.home() / ".ara" / "agents", "user")

    # 4. Installed `ara.resources` packages' `agents/`.
    if include_packages:
        for pkg_name, agents_dir in discover_resource_subdirs(
            "agents", workspace_dir=workspace_dir
        ):
            _scan_dir(agents_dir, f"pkg:{pkg_name}")

    return specs


def resolve_agent_spec(
    spec_ref: str | Path,
    *,
    workspace_dir: Path | None = None,
    allow_untrusted_path: bool = False,
) -> Path:
    """Resolve an agent name or explicit YAML path with built-in protection and trust gating."""
    if isinstance(spec_ref, str):
        stripped = spec_ref.strip()
        is_bare_name = (
            "/" not in stripped
            and "\\" not in stripped
            and not stripped.endswith((".yaml", ".yml"))
        )
        if is_bare_name:
            specs = discover_agent_specs(workspace_dir)
            entry = specs.get(stripped)
            if entry is not None:
                return entry.path
            raise FileNotFoundError(
                f"Agent spec {stripped!r} not found (available: {', '.join(sorted(specs))})"
            )

    path = Path(spec_ref).expanduser()
    if not path.is_absolute() and workspace_dir is not None and not path.exists():
        cand = workspace_dir / path
        if cand.exists():
            path = cand
    resolved = path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Agent spec file not found: {spec_ref}")

    # Guard direct paths inside an untrusted workspace (e.g. `dynamic_workflow.py`).
    if (
        not allow_untrusted_path
        and workspace_dir is not None
        and not _is_inside(resolved, BUILTIN_AGENTS_DIR)
        and not _is_inside(resolved, Path.home() / ".ara" / "agents")
        and _is_inside(resolved, workspace_dir)
        and not is_workspace_trusted(workspace_dir)
    ):
        raise PermissionError(
            f"Agent spec {resolved} lies inside untrusted workspace {workspace_dir}. "
            "Run `ara trust` to approve workspace agent specs."
        )
    return resolved


# ── Package Listing & Isolated Validation ────────────────────────────────────


@dataclass
class InstalledPackageInfo:
    name: str
    version: str
    in_overlay: bool
    enabled: bool = True
    plugins: list[str] = field(default_factory=list)
    tui: list[str] = field(default_factory=list)
    resources: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "in_overlay": self.in_overlay,
            "enabled": self.enabled,
            "plugins": list(self.plugins),
            "tui": list(self.tui),
            "resources": list(self.resources),
        }


def list_installed_packages(workspace_dir: Path | None = None) -> list[InstalledPackageInfo]:
    """List Ara packages in the overlay and host environment with their entry points."""
    activate_overlay()
    ov_root = overlay_dir().resolve()
    declared_overlay: set[str] = set()
    pyproject = overlay_pyproject_path()
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            for dep in data.get("project", {}).get("dependencies", []) or []:
                m = _REQ_NAME_RE.match(str(dep))
                if m:
                    declared_overlay.add(_normalize_dist_name(m.group(1)))
        except Exception:
            pass

    trusted = is_workspace_trusted(workspace_dir) if workspace_dir is not None else False
    configs = read_plugin_configs(workspace_dir, trusted=trusted)
    by_dist: dict[str, InstalledPackageInfo] = {}

    for group, attr in (
        ("ara.plugins", "plugins"),
        ("ara.tui", "tui"),
        ("ara.resources", "resources"),
    ):
        for ep in importlib.metadata.entry_points(group=group):
            dist = ep.dist
            dist_name = dist.metadata.get("Name") if dist is not None else ep.name
            if not dist_name:
                dist_name = ep.name
            norm = _normalize_dist_name(dist_name)
            dist_path = getattr(dist, "_path", None) if dist is not None else None
            in_ov = norm in declared_overlay or (
                dist_path is not None and _is_inside(Path(dist_path), ov_root)
            )
            info = by_dist.get(norm)
            if info is None:
                info = InstalledPackageInfo(
                    name=dist_name,
                    version=dist.version if dist is not None else "unknown",
                    in_overlay=in_ov,
                    enabled=is_plugin_enabled(ep.name, configs),
                )
                by_dist[norm] = info
            lst: list[str] = getattr(info, attr)
            if ep.name not in lst:
                lst.append(ep.name)
            if not is_plugin_enabled(ep.name, configs):
                info.enabled = False

    # Include overlay packages even if they declare zero entry points yet.
    for dist in importlib.metadata.distributions():
        raw_name = dist.metadata.get("Name")
        if not raw_name:
            continue
        norm = _normalize_dist_name(raw_name)
        if norm in declared_overlay and norm not in by_dist:
            by_dist[norm] = InstalledPackageInfo(
                name=raw_name,
                version=dist.version or "unknown",
                in_overlay=True,
                enabled=is_plugin_enabled(norm, configs),
            )

    return sorted(by_dist.values(), key=lambda p: p.name.lower())


_CHECK_SUBPROCESS_SCRIPT = r"""
import json, sys
from pathlib import Path

payload = json.loads(sys.argv[1])
for entry in payload["sys_path"]:
    if entry and entry not in sys.path:
        sys.path.append(entry)

from ara.core.plugins import PluginRegistry, _load_extension_from_file, _extract_static_tool_names, LoadedExtension
from ara.core.canvas_templates import discover_canvas_templates, load_canvas_template_file
from ara.packages import BUILTIN_AGENTS_DIR, list_installed_packages
from ara.themes import discover_themes, load_theme_file

ws = Path(payload["workspace_dir"])
target = Path(payload["target_path"]) if payload.get("target_path") else None

base_tools = set()
try:
    from ara.main import load_agent
    from ara.core.session import _collect_agent_tool_names
    ara_yaml = BUILTIN_AGENTS_DIR / "ara.yaml"
    if ara_yaml.is_file():
        base_tools = _collect_agent_tool_names(load_agent(ara_yaml))
except Exception:
    base_tools = set()

errors = []
loaded = []
themes = []
canvas_templates = []
untrusted_workspace = False
untrusted_items = []

if target is not None:
    if target.is_file():
        if target.suffix.lower() == ".toml":
            try:
                theme = load_theme_file(target, source="workspace")
                themes.append(theme.name)
            except BaseException as exc:
                errors.append({"source": str(target), "error": f"{type(exc).__name__}: {exc}"})
        elif target.suffix.lower() in (".yaml", ".yml", ".json"):
            try:
                tpl = load_canvas_template_file(target, source="workspace")
                canvas_templates.append(tpl.spec.name)
            except BaseException as exc:
                errors.append({"source": str(target), "error": f"{type(exc).__name__}: {exc}"})
        else:
            try:
                ext, content_hash = _load_extension_from_file(target, name=target.stem)
                cap = ext.materialize_capability(target.stem)
                hooks = ext.materialize_hooks(target.stem)
                entry = LoadedExtension(
                    name=target.stem,
                    extension=ext,
                    source="workspace",
                    source_label=str(target),
                    fingerprint=content_hash,
                    config_fingerprint="",
                    config_value=None,
                    capability=cap,
                    hooks=hooks,
                )
                clash = [t for t in _extract_static_tool_names(entry) if t in base_tools]
                if clash:
                    raise ValueError(f"Duplicate tool name(s) {clash} collide with built-in agent tools")
                loaded.append(target.stem)
            except BaseException as exc:
                errors.append({"source": str(target), "error": f"{type(exc).__name__}: {exc}"})
    elif target.is_dir():
        reg = PluginRegistry(
            workspace_dir=ws,
            plugin_dirs=[(target, "workspace")],
            load_entry_points=False,
            trust_workspace_override=True,
        )
        _gen, res = reg.prepare(base_tool_names=base_tools)
        loaded = list(res.loaded)
        errors = [e.model_dump(mode="json") for e in res.errors]
        t_map, t_errs = discover_themes(None, extra_dirs=[target], include_packages=False)
        themes = sorted(t_map.keys())
        for src, msg in t_errs:
            errors.append({"source": src, "error": msg})
        c_dirs = []
        if target.name == "canvases":
            c_dirs.append(target)
        elif (target / "canvases").is_dir():
            c_dirs.append(target / "canvases")
        if c_dirs:
            c_map, c_errs = discover_canvas_templates(None, extra_dirs=c_dirs, include_packages=False)
            canvas_templates = sorted(c_map.keys())
            for c_err in c_errs:
                errors.append(c_err.model_dump(mode="json"))
    else:
        errors.append({"source": str(target), "error": "Target path does not exist"})
else:
    reg = PluginRegistry.for_workspace(ws)
    _gen, res = reg.prepare(base_tool_names=base_tools)
    loaded = list(res.loaded)
    errors = [e.model_dump(mode="json") for e in res.errors]
    untrusted_workspace = bool(res.untrusted_workspace)
    untrusted_items = list(res.untrusted_items)
    t_map, t_errs = discover_themes(ws)
    themes = sorted(t_map.keys())
    for src, msg in t_errs:
        errors.append({"source": src, "error": msg})
    c_map, c_errs = discover_canvas_templates(ws)
    canvas_templates = sorted(c_map.keys())
    for c_err in c_errs:
        errors.append(c_err.model_dump(mode="json"))

pkgs = [p.to_dict() for p in list_installed_packages(ws)]
out = {
    "ok": len(errors) == 0,
    "loaded": loaded,
    "themes": themes,
    "canvas_templates": canvas_templates,
    "errors": errors,
    "untrusted_workspace": untrusted_workspace,
    "untrusted_items": untrusted_items,
    "packages": pkgs,
}
print(json.dumps(out))
"""


def check_extensions_isolated(
    workspace_dir: Path | None = None,
    *,
    target_path: Path | None = None,
) -> dict[str, Any]:
    """Validate extensions in an isolated `sys.executable -I` subprocess (no lifespans started).

    Runs with neutral `cwd` (`tempfile.gettempdir()`) and sanitized `sys.path`
    (excluding `""` and `workspace_dir`) so untrusted repo-root modules cannot
    shadow stdlib or host packages.
    """
    ws = (workspace_dir or Path.cwd()).resolve()
    target = target_path.resolve() if target_path is not None else None
    clean_sys_path = [
        p
        for p in sys.path
        if p
        and Path(p).resolve() != ws
        and Path(p).resolve() != Path.cwd().resolve()
    ]
    payload = json.dumps(
        {
            "workspace_dir": str(ws),
            "target_path": str(target) if target is not None else None,
            "sys_path": clean_sys_path,
        }
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", _CHECK_SUBPROCESS_SCRIPT, payload],
        cwd=tempfile.gettempdir(),
        env=dict(os.environ),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        return {
            "ok": False,
            "loaded": [],
            "errors": [{"source": "check", "error": detail}],
            "untrusted_workspace": False,
            "untrusted_items": [],
            "packages": [],
        }
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return {
            "ok": False,
            "loaded": [],
            "errors": [{"source": "check", "error": f"Invalid checker JSON: {exc}"}],
            "untrusted_workspace": False,
            "untrusted_items": [],
            "packages": [],
        }
