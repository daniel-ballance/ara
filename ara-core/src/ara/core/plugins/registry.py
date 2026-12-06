"""Plugin discovery, trust gating, validation, and refcounted generation registry."""

from __future__ import annotations

import hashlib
import importlib
import importlib.metadata
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from pydantic_ai.capabilities import AbstractCapability

from ara.core.a2ui import StatusChip
from ara.core.plugins.contract import (
    CommandSpec,
    Extension,
    ExtensionSource,
    PluginLoadError,
    PluginSummary,
    PromptTemplate,
    ReloadResult,
    SlashCommand,
)
from ara.core.plugins.generation import (
    LoadedExtension,
    PluginGeneration,
    extract_static_tool_names,
)
from ara.core.plugins.loader import (
    _coerce_extension,
    _config_fingerprint,
    _load_prompt_template,
    _validate_extension_config,
    load_extension_from_file,
)
from ara.plugin_config import is_plugin_enabled, plugin_raw_config, read_plugin_configs
from ara.trust import discover_untrusted_project_items, is_workspace_trusted


class PluginRegistry:
    """Discovers, validates, and builds refcounted `PluginGeneration` snapshots."""

    def __init__(
        self,
        *,
        workspace_dir: Path | None = None,
        plugin_dirs: Sequence[tuple[Path, ExtensionSource]] | Sequence[Path] = (),
        prompt_dirs: Sequence[Path] = (),
        builtins: Sequence[Extension[Any]] = (),
        load_entry_points: bool = True,
        trust_workspace_override: bool | None = None,
        allow_project_code: bool = True,
    ) -> None:
        self._workspace_dir = workspace_dir.resolve() if workspace_dir is not None else None
        self._explicit_plugin_dirs: list[tuple[Path, ExtensionSource]] = [
            (item[0].expanduser(), item[1])
            if isinstance(item, tuple)
            else (item.expanduser(), "user")
            for item in plugin_dirs
        ]
        self._explicit_prompt_dirs = [p.expanduser() for p in prompt_dirs]
        self._builtins: list[Extension[Any]] = list(builtins)
        self._load_entry_points = load_entry_points
        self._trust_override = trust_workspace_override
        self._allow_project_code = allow_project_code
        self._generation_counter = 0
        self._current = PluginGeneration(generation_id=0)

    @classmethod
    def for_workspace(
        cls,
        workspace_dir: Path,
        *,
        builtins: Sequence[Extension[Any]] = (),
        load_entry_points: bool = True,
        trust_workspace_override: bool | None = None,
    ) -> PluginRegistry:
        return cls(
            workspace_dir=workspace_dir.resolve(),
            builtins=builtins,
            load_entry_points=load_entry_points,
            trust_workspace_override=trust_workspace_override,
        )

    @property
    def workspace_dir(self) -> Path | None:
        return self._workspace_dir

    @property
    def builtins(self) -> tuple[Extension[Any], ...]:
        return tuple(self._builtins)

    @property
    def explicit_plugin_dirs(self) -> tuple[tuple[Path, ExtensionSource], ...]:
        return tuple(self._explicit_plugin_dirs)

    @property
    def load_entry_points(self) -> bool:
        return self._load_entry_points

    @property
    def trust_override(self) -> bool | None:
        return self._trust_override

    @property
    def current(self) -> PluginGeneration:
        return self._current

    @property
    def plugins(self) -> tuple[LoadedExtension, ...]:
        return self._current.extensions

    @property
    def prompts(self) -> dict[str, PromptTemplate]:
        return dict(self._current.prompts)

    @property
    def errors(self) -> tuple[PluginLoadError, ...]:
        return self._current.errors

    def set_builtins(self, builtins: Sequence[Extension[Any]]) -> None:
        self._builtins = list(builtins)

    def _is_trusted(self) -> bool:
        if not self._allow_project_code or self._workspace_dir is None:
            return False
        if self._trust_override is not None:
            return self._trust_override
        return is_workspace_trusted(self._workspace_dir)

    def prepare(
        self,
        *,
        previous: PluginGeneration | None = None,
        base_tool_names: Iterable[str] = (),
        builtins_override: Sequence[Extension[Any]] | None = None,
    ) -> tuple[PluginGeneration, ReloadResult]:
        """Discover and validate a candidate `PluginGeneration` without mutating `self._current`."""
        self._generation_counter += 1
        gen_id = self._generation_counter
        prev_gen = previous if previous is not None else self._current

        trusted = self._is_trusted()
        untrusted_items: list[str] = (
            discover_untrusted_project_items(self._workspace_dir)
            if (self._workspace_dir is not None and self._allow_project_code and not trusted)
            else []
        )

        # Activate user uv overlay lazily only when entry points are enabled.
        if self._load_entry_points:
            try:
                from ara.packages import activate_overlay

                activate_overlay()
                importlib.invalidate_caches()
            except Exception:
                pass

        configs = read_plugin_configs(self._workspace_dir, trusted=trusted)
        loaded: list[LoadedExtension] = []
        errors: list[PluginLoadError] = []
        seen_names: set[str] = set()
        used_tools: dict[str, str] = dict.fromkeys(base_tool_names, "<agent>")

        def _try_admit(
            name: str,
            source: ExtensionSource,
            source_label: str,
            fingerprint: str,
            loader: Callable[[], Extension[Any]],
            *,
            preloaded_ext: Extension[Any] | None = None,
        ) -> None:
            if name in seen_names:
                return
            if name != "ara" and not is_plugin_enabled(name, configs):
                seen_names.add(name)
                return

            raw_cfg = plugin_raw_config(name, configs)
            # Reuse unchanged already-loaded extension from previous generation (warm MCP, etc.)
            prev_loaded = prev_gen.get(name) if prev_gen is not None else None
            if (
                prev_loaded is not None
                and prev_loaded.source == source
                and prev_loaded.fingerprint == fingerprint
                and prev_loaded.started
            ):
                fp_target = preloaded_ext if preloaded_ext is not None else prev_loaded.extension
                cfg_fp = _config_fingerprint(raw_cfg, fp_target)
                if prev_loaded.config_fingerprint == cfg_fp:
                    # Still verify no tool-name collision against newly added plugins.
                    new_tools = extract_static_tool_names(prev_loaded)
                    clash = [t for t in new_tools if t in used_tools and used_tools[t] != name]
                    if clash:
                        errors.append(
                            PluginLoadError(
                                source=source_label,
                                error=f"Duplicate tool name(s) {clash} already provided by {used_tools[clash[0]]!r}",
                            )
                        )
                        return
                    for t in new_tools:
                        used_tools[t] = name
                    loaded.append(prev_loaded)
                    seen_names.add(name)
                    return

            try:
                ext = preloaded_ext if preloaded_ext is not None else loader()
                cfg_fp = _config_fingerprint(raw_cfg, ext)
                cfg_val = _validate_extension_config(ext, raw_cfg)
                ext._bound_name = name
                cap = ext.materialize_capability(name)
                hooks = ext.materialize_hooks(name)
                entry = LoadedExtension(
                    name=name,
                    extension=ext,
                    source=source,
                    source_label=source_label,
                    fingerprint=fingerprint,
                    config_fingerprint=cfg_fp,
                    config_value=cfg_val,
                    capability=cap,
                    hooks=hooks,
                )
                new_tools = extract_static_tool_names(entry)
                clash = [t for t in new_tools if t in used_tools]
                if clash:
                    raise ValueError(
                        f"Duplicate tool name(s) {clash} already provided by {used_tools[clash[0]]!r}"
                    )
                for t in new_tools:
                    used_tools[t] = name
                loaded.append(entry)
                seen_names.add(name)
            except ValidationError as exc:
                errors.append(
                    PluginLoadError(source=source_label, error=f"Config validation failed: {exc}")
                )
            except BaseException as exc:
                if isinstance(exc, KeyboardInterrupt):
                    raise
                errors.append(
                    PluginLoadError(source=source_label, error=f"{type(exc).__name__}: {exc}")
                )

        # 1. Builtins (core `ara`, `mcp`, etc.) — `ara` is reserved and always first.
        active_builtins = list(builtins_override) if builtins_override is not None else list(self._builtins)
        for builtin in active_builtins:
            bname = builtin.name or "builtin"
            bfp = (
                f"builtin:{bname}"
                if builtin._config_fingerprint_fn is not None
                else f"builtin:{id(builtin)}"
            )
            _try_admit(
                bname,
                "builtin",
                f"builtin:{bname}",
                bfp,
                lambda _b=builtin: _b,
                preloaded_ext=builtin,
            )

        # 2. Loose directories: workspace `.ara/plugins/` (when trusted) > `~/.ara/plugins/`.
        scan_dirs: list[tuple[Path, ExtensionSource]] = []
        if self._explicit_plugin_dirs:
            scan_dirs.extend(self._explicit_plugin_dirs)
        elif self._workspace_dir is not None:
            if trusted:
                scan_dirs.append((self._workspace_dir / ".ara" / "plugins", "workspace"))
            scan_dirs.append((Path.home() / ".ara" / "plugins", "user"))

        for directory, src in scan_dirs:
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.py")):
                if path.name.startswith("_"):
                    continue
                stem = path.stem
                if stem == "ara":
                    errors.append(
                        PluginLoadError(
                            source=str(path),
                            error="Plugin name 'ara' is reserved for core commands.",
                        )
                    )
                    continue
                if stem in seen_names:
                    continue
                if not is_plugin_enabled(stem, configs):
                    seen_names.add(stem)
                    continue
                try:
                    file_hash = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
                except OSError as exc:
                    errors.append(PluginLoadError(source=str(path), error=str(exc)))
                    continue
                _try_admit(
                    stem,
                    src,
                    str(path),
                    f"file:{path.resolve()}:{file_hash}",
                    lambda _p=path, _n=stem: load_extension_from_file(_p, name=_n)[0],
                )

        # 3. Installed `ara.plugins` entry points.
        if self._load_entry_points:
            for ep in importlib.metadata.entry_points(group="ara.plugins"):
                ep_name = ep.name
                if ep_name == "ara":
                    errors.append(
                        PluginLoadError(
                            source=f"entrypoint:{ep_name}",
                            error="Plugin name 'ara' is reserved for core commands.",
                        )
                    )
                    continue
                if ep_name in seen_names:
                    continue
                if not is_plugin_enabled(ep_name, configs):
                    seen_names.add(ep_name)
                    continue
                _try_admit(
                    ep_name,
                    "package",
                    f"entrypoint:{ep_name}",
                    f"ep:{ep.value}",
                    lambda _ep=ep, _n=ep_name: _coerce_extension(_ep.load(), name=_n),
                )

        # 4. Prompts: workspace `.ara/prompts/` > `~/.ara/prompts/` > package `prompts/`.
        prompts: dict[str, PromptTemplate] = {}
        prompt_dirs: list[tuple[Path, str]] = []
        if self._explicit_prompt_dirs:
            prompt_dirs.extend((d, "prompt") for d in self._explicit_prompt_dirs)
        elif self._workspace_dir is not None:
            prompt_dirs.append((self._workspace_dir / ".ara" / "prompts", "workspace"))
            prompt_dirs.append((Path.home() / ".ara" / "prompts", "user"))
        if self._load_entry_points:
            try:
                from ara.packages import discover_resource_subdirs

                for pkg_name, pdir in discover_resource_subdirs("prompts"):
                    prompt_dirs.append((pdir, f"pkg:{pkg_name}"))
            except Exception:
                pass

        for pdir, psrc in prompt_dirs:
            if not pdir.is_dir():
                continue
            for path in sorted(pdir.glob("*.md")):
                if path.name.startswith("_"):
                    continue
                try:
                    tpl = _load_prompt_template(path, source=psrc)
                except Exception as exc:
                    errors.append(
                        PluginLoadError(source=str(path), error=f"{type(exc).__name__}: {exc}")
                    )
                    continue
                prompts.setdefault(tpl.name.lower(), tpl)

        generation = PluginGeneration(
            generation_id=gen_id,
            extensions=tuple(loaded),
            prompts=prompts,
            errors=tuple(errors),
            untrusted_workspace=bool(untrusted_items),
            untrusted_items=tuple(untrusted_items),
        )
        result = ReloadResult(
            loaded=[e.name for e in loaded],
            plugins=generation.summaries(),
            prompts=sorted(prompts.keys()),
            errors=list(errors),
            untrusted_workspace=bool(untrusted_items),
            untrusted_items=list(untrusted_items),
        )
        return generation, result

    def commit(self, generation: PluginGeneration) -> PluginGeneration:
        """Atomically replace `self._current` and return the previous generation."""
        old = self._current
        self._current = generation
        return old

    def reload(self, *, base_tool_names: Iterable[str] = ()) -> ReloadResult:
        """Synchronous prepare+commit for offline validation and test initialization."""
        gen, result = self.prepare(base_tool_names=base_tool_names)
        self.commit(gen)
        return result

    # Convenience proxies to `self._current`
    def capabilities(self) -> list[AbstractCapability[Any]]:
        return self._current.capabilities()

    def commands(self) -> dict[str, SlashCommand]:
        return self._current.commands()

    def command_specs(self) -> list[CommandSpec]:
        return self._current.command_specs()

    def status_chips(self) -> list[StatusChip]:
        return self._current.status_chips()

    def summaries(self) -> list[PluginSummary]:
        return self._current.summaries()
