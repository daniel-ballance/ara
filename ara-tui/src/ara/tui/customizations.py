"""Interface-specific TUI customizations (`.ara/tui/` & `~/.ara/tui/`).

Strictly scoped to `ara-tui` — never imported by `ara-core` or core plugins.
Supports:
  - Custom Textual A2UI widget renderers (`A2UI_COMPONENTS` dict in `.ara/tui/*.py`)
  - Custom Textual `Theme` objects (`THEMES` in `.ara/tui/*.py` or `.ara/tui/themes/*.toml`)
"""

from __future__ import annotations

import tomllib
import types
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from textual.theme import Theme
from textual.widget import Widget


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
    errors: tuple[CustomizationError, ...] = ()


class TuiCustomizations:
    """Discovers and hot-reloads Textual-only themes and custom A2UI component renderers."""

    def __init__(
        self,
        *,
        tui_dirs: Sequence[Path] = (),
        extra_components: dict[str, Callable[[dict[str, Any]], Widget]] | None = None,
        extra_themes: Sequence[Theme] = (),
    ) -> None:
        self._tui_dirs = [p.expanduser() for p in tui_dirs]
        self._extra_components = {k.lower(): v for k, v in (extra_components or {}).items()}
        self._extra_themes = list(extra_themes)
        self._components: dict[str, Callable[[dict[str, Any]], Widget]] = {}
        self._themes: dict[str, Theme] = {}
        self._errors: list[CustomizationError] = []
        self._generation = 0

    @classmethod
    def for_workspace(cls, workspace_dir: Path) -> TuiCustomizations:
        root = workspace_dir.resolve()
        return cls(tui_dirs=[root / ".ara" / "tui", Path.home() / ".ara" / "tui"])

    @property
    def a2ui_components(self) -> dict[str, Callable[[dict[str, Any]], Widget]]:
        return dict(self._components)

    @property
    def themes(self) -> dict[str, Theme]:
        return dict(self._themes)

    @property
    def errors(self) -> tuple[CustomizationError, ...]:
        return tuple(self._errors)

    def reload(self) -> CustomizationReloadResult:
        """Reload all `.ara/tui/*.py` modules and `.ara/tui/themes/*.toml` palettes."""
        self._generation += 1
        components: dict[str, Callable[[dict[str, Any]], Widget]] = dict(self._extra_components)
        themes: dict[str, Theme] = {t.name: t for t in self._extra_themes}
        errors: list[CustomizationError] = []

        for directory in self._tui_dirs:
            if not directory.is_dir():
                continue

            for py_path in sorted(directory.glob("*.py")):
                if py_path.name.startswith("_"):
                    continue
                try:
                    mod = _exec_module(py_path, generation=self._generation)
                    raw_comps = getattr(mod, "A2UI_COMPONENTS", None)
                    if isinstance(raw_comps, dict):
                        for kind, fn in raw_comps.items():
                            if callable(fn):
                                components[str(kind).lower()] = fn
                    raw_themes = getattr(mod, "THEMES", None)
                    if isinstance(raw_themes, Sequence):
                        for t in raw_themes:
                            if isinstance(t, Theme):
                                themes[t.name] = t
                    single_theme = getattr(mod, "THEME", None)
                    if isinstance(single_theme, Theme):
                        themes[single_theme.name] = single_theme
                except Exception as exc:
                    errors.append(
                        CustomizationError(source=str(py_path), error=f"{type(exc).__name__}: {exc}")
                    )

            themes_dir = directory / "themes"
            if themes_dir.is_dir():
                for toml_path in sorted(themes_dir.glob("*.toml")):
                    try:
                        theme = _load_toml_theme(toml_path)
                        themes[theme.name] = theme
                    except Exception as exc:
                        errors.append(
                            CustomizationError(
                                source=str(toml_path), error=f"{type(exc).__name__}: {exc}"
                            )
                        )

        self._components = components
        self._themes = themes
        self._errors = errors
        return CustomizationReloadResult(
            components=tuple(sorted(components.keys())),
            themes=tuple(sorted(themes.keys())),
            errors=tuple(errors),
        )


def _exec_module(path: Path, *, generation: int) -> types.ModuleType:
    mod_name = f"_ara_tui_custom_{path.stem}_{generation}"
    module = types.ModuleType(mod_name)
    module.__file__ = str(path)
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), module.__dict__)
    return module


def _load_toml_theme(path: Path) -> Theme:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    name = str(data.get("name") or path.stem)
    return Theme(
        name=name,
        primary=str(data.get("primary") or "#8aa4c8"),
        secondary=data.get("secondary"),
        warning=data.get("warning") or "#d9a35c",
        error=data.get("error") or "#d7706f",
        success=data.get("success") or "#7fb685",
        accent=data.get("accent") or "#d9a35c",
        foreground=data.get("foreground") or "#d6d8dc",
        background=data.get("background") or "#0e0f11",
        surface=data.get("surface") or "#16181c",
        panel=data.get("panel") or "#23262d",
        dark=bool(data.get("dark", True)),
    )
