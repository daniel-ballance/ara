"""Operator-authorized capability entry points. Workspace YAML only selects bare names."""

import site
import tomllib
from importlib import metadata
from importlib.util import find_spec
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from ara.settings import user_config_dir


class _Allowlist(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capabilities: dict[str, str] = Field(default_factory=dict)


def installed_targets(reserved: set[str]) -> dict[str, str]:
    path = user_config_dir() / "capabilities.toml"
    if not path.is_file():
        return {}
    with path.open("rb") as stream:
        allowed = _Allowlist.model_validate(tomllib.load(stream)).capabilities
    from ara.packages import overlay_site_packages

    roots = {Path(p).resolve() for p in site.getsitepackages()}
    roots.add(overlay_site_packages().resolve())
    if site.ENABLE_USER_SITE:
        roots.add(Path(site.getusersitepackages()).resolve())
    targets = {}
    for name, package in allowed.items():
        if not name.isidentifier() or name in reserved:
            raise ValueError(f"Invalid or reserved capability name {name!r} in {path}")
        distribution = metadata.distribution(package)
        matches = distribution.entry_points.select(group="pydantic_ai.capabilities", name=name)
        if len(matches) != 1:
            raise ValueError(f"Expected a single pydantic_ai.capabilities entry for {name} in {package}")
        # A repository on sys.path can shadow either the distribution metadata or
        # the module. Inspect only the top-level spec to avoid importing any code.
        entry = matches[name]
        root = Path(str(distribution.locate_file(""))).resolve()
        if root not in roots:
            raise ValueError(f"Capability package {package!r} must be installed in site-packages")
        module = find_spec(entry.module.partition(".")[0])
        if module is None or not module.origin or not Path(module.origin).resolve().is_relative_to(root):
            raise ValueError(f"Capability module {entry.module!r} must come from {root}")
        targets[name] = entry.value
    return targets
