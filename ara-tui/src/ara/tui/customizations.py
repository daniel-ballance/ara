"""Interface-specific TUI customizations (`.ara/tui/`, `~/.ara/tui/`, and `ara.tui` packages).

Strictly scoped to `ara-tui` — never imported by `ara-core`, and never imports
`pydantic_ai` or `ara.core.plugins` so remote `--url` TUI stays lightweight.

Supports:
  - Custom Textual A2UI widget renderers (`A2UI_COMPONENTS` dict; cannot override `button`/`action`)
  - Unified TOML themes (`.ara/themes/`, `~/.ara/themes/`, package `themes/`, plus legacy `tui/themes/`)
    and Textual `THEMES`/`THEME` objects (built-in names non-shadowable)
  - Custom Textual CSS (`CSS` global in `.py` or `.tcss` files)
  - Custom keybindings (`KEYBINDINGS` sequence of `(keys, action, description)` or `Binding`):
    a keymap action ID (`canvas.toggle`) remaps that action; any other Textual action becomes a
    `custom.<action>` keymap entry. Applied via the app's `apply_keybindings()` keymap hook.
  - Lifecycle hook (`setup(app) -> dispose | None`)
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import sys
import types
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from textual.binding import Binding
from textual.theme import Theme
from textual.widget import Widget

from ara.packages import activate_overlay, discover_resource_subdirs
from ara.plugin_config import is_plugin_enabled, read_plugin_configs
from ara.themes import BUILTIN_THEME_NAMES, discover_themes
from ara.trust import is_workspace_trusted

PROTECTED_A2UI_KINDS: frozenset[str] = frozenset({"button", "action"})
_PROTECTED_A2UI_KINDS = PROTECTED_A2UI_KINDS


def _remove_stylesheet_sources(stylesheet: Any, keys: list[tuple[str, str]]) -> None:
    """Remove previously added CSS source entries and mark the stylesheet dirty."""
    # SHIM(textual): Textual's Stylesheet has no public `remove_source(read_from)` API.
    # Remove when: Textual provides public `Stylesheet.remove_source()`.
    if stylesheet is None or not keys:
        return
    for key in keys:
        stylesheet.source.pop(key, None)
    keys.clear()
    stylesheet._require_parse = True
    stylesheet._rules_map = None


def _ingest_custom_components(
    mod: types.ModuleType,
    source_label: str,
    components: dict[str, Callable[[dict[str, Any]], Widget]],
    component_names: dict[str, str],
    component_specs: dict[str, dict[str, Any]],
    errors: list[CustomizationError],
) -> None:
    raw_comps = getattr(mod, "A2UI_COMPONENTS", None)
    if isinstance(raw_comps, dict):
        for kind, fn in raw_comps.items():
            display_name = str(kind).strip()
            norm_kind = display_name.lower()
            if norm_kind in PROTECTED_A2UI_KINDS:
                errors.append(
                    CustomizationError(
                        source=source_label,
                        error=f"Cannot override protected built-in A2UI component {norm_kind!r}.",
                    )
                )
                continue
            if callable(fn):
                components[norm_kind] = fn
                component_names[norm_kind] = display_name

    raw_specs = getattr(mod, "A2UI_COMPONENT_SPECS", None)
    if isinstance(raw_specs, dict):
        for kind, spec in raw_specs.items():
            display_name = str(kind).strip()
            norm_kind = display_name.lower()
            if not display_name or norm_kind in PROTECTED_A2UI_KINDS or not isinstance(spec, dict):
                continue
            component_specs[norm_kind] = {**spec, "name": str(spec.get("name") or display_name)}
            component_names.setdefault(norm_kind, display_name)


@dataclass(frozen=True, slots=True)
class CustomizationError:
    """One non-fatal error encountered while loading a TUI customization file."""

    source: str
    error: str


@dataclass(frozen=True, slots=True)
class CustomizationReloadResult:
    """Summary returned by `TuiCustomizations.reload()`."""

    components: tuple[str, ...] = ()
    themes: tuple[str, ...] = ()
    styles: tuple[str, ...] = ()
    keybindings: int = 0
    errors: tuple[CustomizationError, ...] = ()


class TuiCustomizations:
    """Discovers, validates, applies, and cleanly hot-reloads Textual-only customizations."""

    def __init__(
        self,
        *,
        workspace_dir: Path | None = None,
        tui_dirs: Sequence[Path] = (),
        extra_components: dict[str, Callable[[dict[str, Any]], Widget]] | None = None,
        extra_component_specs: dict[str, dict[str, Any]] | None = None,
        extra_themes: Sequence[Theme] = (),
        load_entry_points: bool = False,
        trust_workspace_override: bool | None = None,
    ) -> None:
        self._workspace_dir = workspace_dir.resolve() if workspace_dir is not None else None
        self._explicit_tui_dirs = [p.expanduser() for p in tui_dirs]
        self._extra_components = {
            k.lower(): v
            for k, v in (extra_components or {}).items()
            if k.lower() not in PROTECTED_A2UI_KINDS
        }
        self._extra_component_names = {
            k.lower(): k
            for k in (extra_components or {})
            if k.lower() not in PROTECTED_A2UI_KINDS
        }
        self._extra_component_specs = {
            k.lower(): {**spec, "name": str(spec.get("name") or k)}
            for k, spec in (extra_component_specs or {}).items()
            if k.lower() not in PROTECTED_A2UI_KINDS and isinstance(spec, dict)
        }
        self._extra_themes = [t for t in extra_themes if t.name not in BUILTIN_THEME_NAMES]
        self._load_entry_points = load_entry_points
        self._trust_override = trust_workspace_override

        self._components: dict[str, Callable[[dict[str, Any]], Widget]] = {}
        self._component_names: dict[str, str] = {}
        self._component_specs: dict[str, dict[str, Any]] = {}
        self._themes: dict[str, Theme] = {}
        self._css_blocks: list[tuple[str, str]] = []  # (source_id, tcss)
        self._keybindings: list[tuple[str, str, str]] = []  # (keys, action, description)
        self._setup_hooks: list[tuple[str, Callable[[Any], Any]]] = []
        self._errors: list[CustomizationError] = []
        self._generation = 0

        # Tracked live handles applied to an `AraTuiApp` so `/reload` replaces them cleanly.
        self._applied_css_keys: list[tuple[str, str]] = []
        self._applied_themes: set[str] = set()
        self._applied_keybindings = False
        self._disposers: list[Callable[[], Any]] = []

    @classmethod
    def for_workspace(cls, workspace_dir: Path) -> TuiCustomizations:
        return cls(workspace_dir=workspace_dir.resolve(), load_entry_points=True)

    @property
    def a2ui_components(self) -> dict[str, Callable[[dict[str, Any]], Widget]]:
        return dict(self._components)

    @property
    def a2ui_component_names(self) -> tuple[str, ...]:
        return tuple(self._component_names.values())

    @property
    def a2ui_component_specs(self) -> dict[str, dict[str, Any]]:
        return dict(self._component_specs)

    @property
    def themes(self) -> dict[str, Theme]:
        return dict(self._themes)

    @property
    def css_blocks(self) -> tuple[tuple[str, str], ...]:
        return tuple(self._css_blocks)

    @property
    def keybindings(self) -> tuple[tuple[str, str, str], ...]:
        return tuple(self._keybindings)

    @property
    def errors(self) -> tuple[CustomizationError, ...]:
        return tuple(self._errors)

    def _is_trusted(self) -> bool:
        if self._trust_override is not None:
            return self._trust_override
        if self._workspace_dir is None:
            return False
        return is_workspace_trusted(self._workspace_dir)

    def reload(self) -> CustomizationReloadResult:
        """Discover and reload all TUI customizations (trust-gated for project-local code)."""
        self._generation += 1
        components: dict[str, Callable[[dict[str, Any]], Widget]] = dict(self._extra_components)
        component_names: dict[str, str] = dict(self._extra_component_names)
        component_specs: dict[str, dict[str, Any]] = dict(self._extra_component_specs)
        themes: dict[str, Theme] = {t.name: t for t in self._extra_themes}
        css_blocks: list[tuple[str, str]] = []
        keybindings: list[tuple[str, str, str]] = []
        setup_hooks: list[tuple[str, Callable[[Any], Any]]] = []
        errors: list[CustomizationError] = []

        trusted = self._is_trusted()
        configs = read_plugin_configs(self._workspace_dir, trusted=trusted)

        def _ingest_module(mod: types.ModuleType, source_label: str) -> None:
            _ingest_custom_components(mod, source_label, components, component_names, component_specs, errors)

            raw_themes = getattr(mod, "THEMES", None)
            if isinstance(raw_themes, Sequence):
                for t in raw_themes:
                    if isinstance(t, Theme) and t.name not in BUILTIN_THEME_NAMES:
                        themes[t.name] = t
            single_theme = getattr(mod, "THEME", None)
            if isinstance(single_theme, Theme) and single_theme.name not in BUILTIN_THEME_NAMES:
                themes[single_theme.name] = single_theme

            raw_css = getattr(mod, "CSS", None)
            if isinstance(raw_css, str) and raw_css.strip():
                css_blocks.append((f"ara-tui:{source_label}", raw_css))

            raw_keys = getattr(mod, "KEYBINDINGS", None)
            if isinstance(raw_keys, Sequence) and not isinstance(raw_keys, (str, bytes)):
                for item in raw_keys:
                    if isinstance(item, Binding):
                        keybindings.append((item.key, item.action, item.description))
                    elif isinstance(item, (tuple, list)) and len(item) >= 2:
                        k = str(item[0])
                        act = str(item[1])
                        desc = str(item[2]) if len(item) >= 3 else ""
                        keybindings.append((k, act, desc))

            setup_fn = getattr(mod, "setup", None)
            if callable(setup_fn):
                setup_hooks.append((source_label, setup_fn))

        # 1. Unified TOML themes (ungated pure data; strict hex + slug validation).
        extra_theme_dirs = [d / "themes" for d in self._explicit_tui_dirs]
        discovered_themes, theme_errs = discover_themes(
            self._workspace_dir,
            extra_dirs=extra_theme_dirs,
            include_packages=self._load_entry_points,
        )
        for t in discovered_themes.values():
            for variant in t.to_textual_variants():
                vname = str(variant["name"])
                if vname not in BUILTIN_THEME_NAMES:
                    themes[vname] = Theme(**variant)
        for src, msg in theme_errs:
            errors.append(CustomizationError(source=src, error=msg))

        # 2. Loose directories: explicit dirs (tests) OR trusted workspace `.ara/tui/` + `~/.ara/tui/`.
        scan_dirs: list[Path] = []
        if self._explicit_tui_dirs:
            scan_dirs.extend(self._explicit_tui_dirs)
        else:
            if self._workspace_dir is not None and trusted:
                scan_dirs.append(self._workspace_dir / ".ara" / "tui")
            scan_dirs.append(Path.home() / ".ara" / "tui")

        for directory in scan_dirs:
            if not directory.is_dir():
                continue
            for tcss_path in sorted(directory.glob("*.tcss")):
                if tcss_path.name.startswith("_"):
                    continue
                try:
                    css_text = tcss_path.read_text(encoding="utf-8")
                    if css_text.strip():
                        css_blocks.append((f"ara-tui-css:{tcss_path.resolve()}", css_text))
                except OSError as exc:
                    errors.append(CustomizationError(source=str(tcss_path), error=str(exc)))

            for py_path in sorted(directory.glob("*.py")):
                if py_path.name.startswith("_"):
                    continue
                if not is_plugin_enabled(py_path.stem, configs):
                    continue
                try:
                    mod = _exec_module(py_path)
                    _ingest_module(mod, str(py_path))
                except BaseException as exc:
                    if isinstance(exc, KeyboardInterrupt):
                        raise
                    errors.append(
                        CustomizationError(source=str(py_path), error=f"{type(exc).__name__}: {exc}")
                    )

        # 3. Installed `ara.tui` entry points + `ara.resources` `tui/*.tcss`.
        if self._load_entry_points:
            activate_overlay()
            for pkg_name, tdir in discover_resource_subdirs(
                "tui", workspace_dir=self._workspace_dir
            ):
                for tcss_path in sorted(tdir.glob("*.tcss")):
                    if tcss_path.name.startswith("_"):
                        continue
                    try:
                        css_text = tcss_path.read_text(encoding="utf-8")
                        if css_text.strip():
                            css_blocks.append((f"ara-tui-pkg:{pkg_name}:{tcss_path.name}", css_text))
                    except OSError as exc:
                        errors.append(CustomizationError(source=str(tcss_path), error=str(exc)))

            for ep in importlib.metadata.entry_points(group="ara.tui"):
                if not is_plugin_enabled(ep.name, configs):
                    continue
                try:
                    loaded = ep.load()
                    if isinstance(loaded, types.ModuleType):
                        _ingest_module(loaded, f"entrypoint:{ep.name}")
                    elif callable(loaded):
                        setup_hooks.append((f"entrypoint:{ep.name}", loaded))
                except BaseException as exc:
                    if isinstance(exc, KeyboardInterrupt):
                        raise
                    errors.append(
                        CustomizationError(
                            source=f"entrypoint:{ep.name}", error=f"{type(exc).__name__}: {exc}"
                        )
                    )

        self._components = components
        self._component_names = component_names
        self._component_specs = component_specs
        self._themes = themes
        self._css_blocks = css_blocks
        self._keybindings = keybindings
        self._setup_hooks = setup_hooks
        self._errors = errors
        return CustomizationReloadResult(
            components=tuple(sorted(components.keys())),
            themes=tuple(sorted(themes.keys())),
            styles=tuple(src for src, _ in css_blocks),
            keybindings=len(keybindings),
            errors=tuple(errors),
        )

    def unapply_from_app(self, app: Any) -> None:
        """Cleanly dispose previous setup hooks, CSS sources, themes, and split keybindings."""
        for dispose in reversed(self._disposers):
            try:
                dispose()
            except Exception:
                pass
        self._disposers.clear()

        _remove_stylesheet_sources(getattr(app, "stylesheet", None), self._applied_css_keys)
        if self._applied_keybindings:
            self._applied_keybindings = False
            hook = getattr(app, "apply_keybindings", None)
            if callable(hook):
                hook(())

        # Unregister removed custom themes using Textual 8's public `unregister_theme()`.
        if self._applied_themes:
            unreg = getattr(app, "unregister_theme", None)
            for tname in list(self._applied_themes):
                if tname not in self._themes:
                    if getattr(app, "theme", None) == tname:
                        try:
                            app.theme = "ara"
                        except Exception:
                            pass
                    if callable(unreg):
                        try:
                            unreg(tname)
                        except Exception:
                            pass
                    self._applied_themes.discard(tname)

    def apply_to_app(self, app: Any) -> None:
        """Replace previously applied TUI customizations on `app` cleanly."""
        self._applied_keybindings = False  # Step 3 replaces the keymap wholesale; skip the reset.
        self.unapply_from_app(app)

        # 1. Register themes.
        for tname, theme in self._themes.items():
            try:
                app.register_theme(theme)
                self._applied_themes.add(tname)
            except Exception as exc:
                self._errors.append(
                    CustomizationError(source=f"theme:{tname}", error=f"{type(exc).__name__}: {exc}")
                )

        # 2. Apply CSS blocks with tracked `read_from` keys, then re-parse and refresh.
        stylesheet = getattr(app, "stylesheet", None)
        if stylesheet is not None:
            for source_id, css_text in self._css_blocks:
                key = (source_id, "")
                try:
                    stylesheet.add_source(css_text, read_from=key)
                    self._applied_css_keys.append(key)
                except Exception as exc:
                    self._errors.append(
                        CustomizationError(source=source_id, error=f"{type(exc).__name__}: {exc}")
                    )
            try:
                stylesheet.parse()
            except Exception as exc:
                _remove_stylesheet_sources(stylesheet, self._applied_css_keys)
                try:
                    stylesheet.parse()
                except Exception:
                    pass
                self._errors.append(
                    CustomizationError(source="tcss", error=f"{type(exc).__name__}: {exc}")
                )
            refresh_css = getattr(app, "refresh_css", None)
            if callable(refresh_css):
                try:
                    refresh_css()
                except Exception:
                    pass

        # 3. Rebuild the declarative keymap: defaults -> `KEYBINDINGS` -> `[tui.keymap]`.
        hook = getattr(app, "apply_keybindings", None)
        if callable(hook):
            for message in hook(self._keybindings) or ():
                self._errors.append(CustomizationError(source="keymap", error=str(message)))
            self._applied_keybindings = True

        # 4. Run `setup(app)` hooks and record returned disposers.
        for source_label, hook in self._setup_hooks:
            try:
                disposer = hook(app)
                if callable(disposer):
                    self._disposers.append(disposer)
            except Exception as exc:
                self._errors.append(
                    CustomizationError(
                        source=f"setup:{source_label}", error=f"{type(exc).__name__}: {exc}"
                    )
                )


def _exec_module(path: Path) -> types.ModuleType:
    code = path.read_bytes()
    digest = hashlib.sha256(str(path.resolve()).encode() + b"\0" + code).hexdigest()[:12]
    mod_name = f"_ara_tui_custom_{path.stem}_{digest}"
    module = types.ModuleType(mod_name)
    module.__file__ = str(path.resolve())
    compiled = compile(code, str(path), "exec", dont_inherit=True)
    sys.modules[mod_name] = module
    try:
        exec(compiled, module.__dict__)
    except BaseException:
        if sys.modules.get(mod_name) is module:
            sys.modules.pop(mod_name, None)
        raise
    return module
