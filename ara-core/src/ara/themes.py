"""Unified, strictly validated TOML themes shared by `ara-tui` and `ara-web`.

Leaf module: stdlib + `pydantic` + `tomllib` (zero `textual` or `pydantic_ai`
imports). Theme files are ungated pure data, so every slug and color value is
strictly regex-validated before emitting CSS or Textual theme kwargs.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

BUILTIN_THEME_NAMES: frozenset[str] = frozenset({"ara", "t3-slate", "omarchy", "paper"})
THEME_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


def _validate_hex(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not HEX_COLOR_RE.match(cleaned):
        raise ValueError(f"Invalid hex color {value!r}; expected #RGB, #RRGGBB, or #RRGGBBAA.")
    return cleaned


class AraTheme(BaseModel):
    """Flat, validated theme palette compiled to both Textual `Theme` and Web `@layer presets` CSS."""

    model_config = ConfigDict(extra="forbid")

    name: str
    label: str = ""
    dark: bool = True
    background: str = "#0e0f11"
    surface: str = "#16181c"
    panel: str = "#23262d"
    foreground: str = "#d6d8dc"
    primary: str = "#8aa4c8"
    secondary: str | None = None
    accent: str = "#d9a35c"
    accent_ink: str | None = None
    success: str = "#7fb685"
    warning: str = "#d9a35c"
    error: str = "#d7706f"
    source: str = ""

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        slug = v.strip().lower()
        if not THEME_SLUG_RE.match(slug):
            raise ValueError(
                f"Invalid theme name {v!r}; must match {THEME_SLUG_RE.pattern!r}."
            )
        if slug in BUILTIN_THEME_NAMES:
            raise ValueError(f"Theme name {slug!r} is reserved for a built-in theme.")
        return slug

    @field_validator(
        "background",
        "surface",
        "panel",
        "foreground",
        "primary",
        "secondary",
        "accent",
        "accent_ink",
        "success",
        "warning",
        "error",
    )
    @classmethod
    def _validate_colors(cls, v: str | None) -> str | None:
        return _validate_hex(v)

    @property
    def display_label(self) -> str:
        if self.label.strip():
            return self.label.strip()
        return self.name.replace("-", " ").title()

    def web_seed_vars(self) -> dict[str, str]:
        """Return CSS seed custom properties for `ara-web` (and pre-paint `localStorage` cache)."""
        accent_ink = self.accent_ink or ("#0e1220" if self.dark else "#ffffff")
        return {
            "--canvas": self.background,
            "--sidebar": self.surface,
            "--ink": self.foreground,
            "--accent": self.accent,
            "--accent-ink": accent_ink,
            "--ok": self.success,
            "--warn": self.warning,
            "--err": self.error,
            "--code-bg": self.surface,
        }

    def to_web_css(self) -> str:
        """Compile this validated theme into an `ara-web` `@layer presets` rule."""
        scheme = "dark" if self.dark else "light"
        decls = [f"    {prop}: {val};" for prop, val in self.web_seed_vars().items()]
        body = "\n".join(decls)
        return (
            "@layer presets {\n"
            f"  :root[data-preset='{self.name}']:not([data-theme]) {{\n"
            f"    color-scheme: {scheme};\n"
            "  }\n"
            f"  :root[data-preset='{self.name}'],\n"
            f"  [data-preset='{self.name}'] {{\n"
            f"{body}\n"
            "  }\n"
            "}\n"
        )

    def to_web_metadata(self) -> dict[str, Any]:
        """Serialize for `GET /customizations`."""
        return {
            "id": self.name,
            "label": self.display_label,
            "dark": self.dark,
            "source": self.source or "custom",
            "seeds": self.web_seed_vars(),
            "css": self.to_web_css(),
        }

    def to_textual_kwargs(self) -> dict[str, Any]:
        """Return kwargs for `textual.theme.Theme(**kwargs)` without importing `textual`."""
        return {
            "name": self.name,
            "primary": self.primary,
            "secondary": self.secondary,
            "warning": self.warning,
            "error": self.error,
            "success": self.success,
            "accent": self.accent,
            "foreground": self.foreground,
            "background": self.background,
            "surface": self.surface,
            "panel": self.panel,
            "dark": self.dark,
        }


def load_theme_file(path: Path, *, source: str = "") -> AraTheme:
    """Parse and strictly validate a single `.toml` theme file."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Theme TOML must be a flat table.")
    payload = dict(data)
    payload.setdefault("name", path.stem)
    payload["source"] = source
    return AraTheme.model_validate(payload)


def discover_themes(
    workspace_dir: Path | None = None,
    *,
    extra_dirs: Sequence[Path] = (),
    include_packages: bool = True,
) -> tuple[dict[str, AraTheme], list[tuple[str, str]]]:
    """Discover all valid themes across workspace, user, and packages.

    Returns `(themes_by_name, errors)` where each error is `(source_path, message)`.
    Precedence: workspace > user > packages > extra_dirs. Built-ins cannot be shadowed.
    """
    dirs: list[tuple[Path, str]] = []
    if workspace_dir is not None:
        root = workspace_dir.resolve()
        dirs.append((root / ".ara" / "themes", "workspace"))
        dirs.append((root / ".ara" / "tui" / "themes", "workspace"))
    home = Path.home()
    dirs.append((home / ".ara" / "themes", "user"))
    dirs.append((home / ".ara" / "tui" / "themes", "user"))
    if include_packages:
        try:
            from ara.packages import discover_resource_subdirs

            for pkg_name, tdir in discover_resource_subdirs(
                "themes", workspace_dir=workspace_dir
            ):
                dirs.append((tdir, f"pkg:{pkg_name}"))
        except Exception:
            pass
    for extra in extra_dirs:
        dirs.append((extra.expanduser(), "custom"))

    themes: dict[str, AraTheme] = {}
    errors: list[tuple[str, str]] = []
    seen_dirs: set[Path] = set()

    for directory, src in dirs:
        if not directory.is_dir():
            continue
        resolved_dir = directory.resolve()
        if resolved_dir in seen_dirs:
            continue
        seen_dirs.add(resolved_dir)
        for toml_path in sorted(directory.glob("*.toml")):
            try:
                theme = load_theme_file(toml_path, source=src)
            except Exception as exc:
                errors.append((str(toml_path), f"{type(exc).__name__}: {exc}"))
                continue
            themes.setdefault(theme.name, theme)

    return themes, errors
