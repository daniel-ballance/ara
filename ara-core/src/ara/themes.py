"""Unified, strictly validated TOML themes shared by `ara-tui` and `ara-web`.

Leaf module: stdlib + `pydantic` + `tomllib` (zero `textual` or `pydantic_ai`
imports). Theme files are ungated pure data, so every slug and color value is
strictly regex-validated before emitting CSS or Textual theme kwargs.

Supports both:
- **Dual-mode themes** with `[dark]` and `[light]` palette tables in a single
  `.toml` file (compiled to CSS `light-dark(...)` tokens for `ara-web` and
  `<slug>-dark` / `<slug>-light` themes for `ara-tui`).
- **Single-mode themes** with `[dark]` or `[light]` alone, or legacy flat
  top-level color fields with `dark = true|false`.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

BUILTIN_THEME_NAMES: frozenset[str] = frozenset({"ara", "t3-slate", "omarchy", "paper"})
THEME_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

_DARK_DEFAULTS: dict[str, str] = {
    "background": "#0e0f11",
    "surface": "#16181c",
    "panel": "#23262d",
    "foreground": "#d6d8dc",
    "primary": "#8aa4c8",
    "accent": "#d9a35c",
    "success": "#7fb685",
    "warning": "#d9a35c",
    "error": "#d7706f",
}

_LIGHT_DEFAULTS: dict[str, str] = {
    "background": "#ffffff",
    "surface": "#f5f5f7",
    "panel": "#e8e8ed",
    "foreground": "#1b1c21",
    "primary": "#3b5bdb",
    "accent": "#3b5bdb",
    "success": "#1a7f4b",
    "warning": "#8f5f00",
    "error": "#c9304a",
}

_PALETTE_FIELDS: frozenset[str] = frozenset(
    {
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
        "code_bg",
    }
)


def _validate_hex(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Invalid hex color {value!r}; expected #RGB, #RRGGBB, or #RRGGBBAA.")
    cleaned = value.strip()
    if not HEX_COLOR_RE.match(cleaned):
        raise ValueError(f"Invalid hex color {value!r}; expected #RGB, #RRGGBB, or #RRGGBBAA.")
    return cleaned


class ThemePalette(BaseModel):
    """One validated color palette (light or dark) inside an `AraTheme`."""

    model_config = ConfigDict(extra="forbid")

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
    code_bg: str | None = None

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
        "code_bg",
    )
    @classmethod
    def _validate_colors(cls, v: str | None) -> str | None:
        return _validate_hex(v)

    def web_seed_vars(self, *, dark: bool) -> dict[str, str]:
        """Return CSS seed custom properties for this single palette."""
        accent_ink = self.accent_ink or ("#0e1220" if dark else "#ffffff")
        return {
            "--canvas": self.background,
            "--sidebar": self.surface,
            "--ink": self.foreground,
            "--accent": self.accent,
            "--accent-ink": accent_ink,
            "--ok": self.success,
            "--warn": self.warning,
            "--err": self.error,
            "--code-bg": self.code_bg or self.surface,
        }

    def to_textual_kwargs(self, *, name: str, dark: bool) -> dict[str, Any]:
        """Return kwargs for `textual.theme.Theme(**kwargs)` without importing `textual`."""
        return {
            "name": name,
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
            "dark": dark,
        }


class AraTheme(BaseModel):
    """Validated theme compiled to Textual `Theme`(s) and Web `@layer presets` CSS.

    Accepts either:
    - Dual-mode tables: `[dark]` and `[light]` (or either table alone), with optional
      shared top-level color defaults merged underneath each table.
    - Legacy flat fields: top-level color fields with `dark = true|false`.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    label: str = ""
    dark: bool = True
    light_palette: ThemePalette | None = None
    dark_palette: ThemePalette | None = None
    source: str = ""

    @model_validator(mode="before")
    @classmethod
    def _normalize_payload(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        raw = dict(data)
        raw_light = raw.get("light")
        raw_dark = raw.get("dark")
        has_light_table = isinstance(raw_light, (dict, ThemePalette))
        has_dark_table = isinstance(raw_dark, (dict, ThemePalette))
        has_flat_colors = any(k in raw for k in _PALETTE_FIELDS)

        # Already normalized (e.g. `model_dump()` round-trip).
        if (
            ("light_palette" in raw or "dark_palette" in raw)
            and not has_light_table
            and not has_dark_table
            and not has_flat_colors
        ):
            return raw

        shared_colors = {k: raw.pop(k) for k in list(raw) if k in _PALETTE_FIELDS}

        if has_light_table or has_dark_table:
            raw.pop("light", None)
            raw.pop("dark", None)
            if "dark" in data and raw_dark is not None and not has_dark_table:
                raise ValueError(
                    "Use `[dark]` and `[light]` palette tables for dual-mode themes "
                    "instead of boolean `dark`."
                )
            if "light" in data and raw_light is not None and not has_light_table:
                raise ValueError("`light` must be a palette table.")

            # Validate any top-level shared colors even if a caller passed `ThemePalette` instances.
            for v in shared_colors.values():
                _validate_hex(v)

            lp: ThemePalette | None = None
            dp: ThemePalette | None = None
            if has_light_table:
                if isinstance(raw_light, ThemePalette):
                    lp = raw_light
                else:
                    lp = ThemePalette.model_validate(
                        {**_LIGHT_DEFAULTS, **shared_colors, **raw_light}
                    )
            if has_dark_table:
                if isinstance(raw_dark, ThemePalette):
                    dp = raw_dark
                else:
                    dp = ThemePalette.model_validate(
                        {**_DARK_DEFAULTS, **shared_colors, **raw_dark}
                    )

            raw["light_palette"] = lp
            raw["dark_palette"] = dp
            raw["dark"] = dp is not None
            return raw

        # Legacy flat single-mode theme.
        if "light" in raw:
            if raw["light"] is not None:
                raise ValueError("`light` must be a palette table.")
            raw.pop("light")

        is_dark = raw.pop("dark", True)
        if not isinstance(is_dark, bool):
            raise ValueError("`dark` must be a boolean or a palette table.")

        if is_dark:
            raw["dark_palette"] = ThemePalette.model_validate({**_DARK_DEFAULTS, **shared_colors})
            raw["light_palette"] = None
        else:
            raw["light_palette"] = ThemePalette.model_validate({**_LIGHT_DEFAULTS, **shared_colors})
            raw["dark_palette"] = None
        raw["dark"] = is_dark
        return raw

    @model_validator(mode="after")
    def _ensure_palette(self) -> AraTheme:
        if self.light_palette is None and self.dark_palette is None:
            raise ValueError(
                "Theme must define at least one palette (`[light]`, `[dark]`, or flat colors)."
            )
        self.dark = self.dark_palette is not None
        return self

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

    @property
    def display_label(self) -> str:
        if self.label.strip():
            return self.label.strip()
        return self.name.replace("-", " ").title()

    @property
    def is_dual_mode(self) -> bool:
        return self.light_palette is not None and self.dark_palette is not None

    @property
    def supported_modes(self) -> tuple[Literal["light", "dark"], ...]:
        if self.is_dual_mode:
            return ("light", "dark")
        if self.dark_palette is not None:
            return ("dark",)
        return ("light",)

    @property
    def default_palette(self) -> ThemePalette:
        palette = self.dark_palette if self.dark_palette is not None else self.light_palette
        assert palette is not None
        return palette

    # Convenience accessors matching the legacy flat `AraTheme` attribute surface.
    @property
    def background(self) -> str:
        return self.default_palette.background

    @property
    def surface(self) -> str:
        return self.default_palette.surface

    @property
    def panel(self) -> str:
        return self.default_palette.panel

    @property
    def foreground(self) -> str:
        return self.default_palette.foreground

    @property
    def primary(self) -> str:
        return self.default_palette.primary

    @property
    def secondary(self) -> str | None:
        return self.default_palette.secondary

    @property
    def accent(self) -> str:
        return self.default_palette.accent

    @property
    def accent_ink(self) -> str | None:
        return self.default_palette.accent_ink

    @property
    def success(self) -> str:
        return self.default_palette.success

    @property
    def warning(self) -> str:
        return self.default_palette.warning

    @property
    def error(self) -> str:
        return self.default_palette.error

    @property
    def code_bg(self) -> str | None:
        return self.default_palette.code_bg

    def palette_for(self, mode: Literal["light", "dark"]) -> ThemePalette | None:
        return self.light_palette if mode == "light" else self.dark_palette

    def web_seed_vars(self) -> dict[str, str]:
        """Return CSS seed custom properties for `ara-web` (and pre-paint `localStorage` cache)."""
        if self.light_palette is not None and self.dark_palette is not None:
            light_seeds = self.light_palette.web_seed_vars(dark=False)
            dark_seeds = self.dark_palette.web_seed_vars(dark=True)
            return {
                prop: f"light-dark({light_seeds[prop]}, {dark_seeds[prop]})"
                for prop in light_seeds
            }
        if self.dark_palette is not None:
            return self.dark_palette.web_seed_vars(dark=True)
        assert self.light_palette is not None
        return self.light_palette.web_seed_vars(dark=False)

    def to_web_css(self) -> str:
        """Compile this validated theme into an `ara-web` `@layer presets` rule."""
        decls: list[str] = []
        if not self.is_dual_mode:
            scheme = "dark" if self.dark_palette is not None else "light"
            decls.append(f"    color-scheme: {scheme};")
        decls.extend(f"    {prop}: {val};" for prop, val in self.web_seed_vars().items())
        body = "\n".join(decls)
        return (
            "@layer presets {\n"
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
            "modes": list(self.supported_modes),
            "source": self.source or "custom",
            "seeds": self.web_seed_vars(),
            "css": self.to_web_css(),
        }

    def to_textual_kwargs(
        self,
        mode: Literal["light", "dark"] | None = None,
        *,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Return kwargs for `textual.theme.Theme(**kwargs)` without importing `textual`."""
        resolved_mode: Literal["light", "dark"]
        if mode is not None:
            resolved_mode = mode
        else:
            resolved_mode = "dark" if self.dark_palette is not None else "light"
        palette = self.palette_for(resolved_mode)
        if palette is None:
            raise ValueError(f"Theme {self.name!r} does not define a {resolved_mode!r} palette.")
        return palette.to_textual_kwargs(
            name=name or self.name,
            dark=(resolved_mode == "dark"),
        )

    def to_textual_variants(self) -> list[dict[str, Any]]:
        """Return one Textual theme kwargs dict for single-mode, or `-dark`/`-light` for dual-mode."""
        if self.is_dual_mode:
            return [
                self.to_textual_kwargs("dark", name=f"{self.name}-dark"),
                self.to_textual_kwargs("light", name=f"{self.name}-light"),
            ]
        return [self.to_textual_kwargs()]


def load_theme_file(path: Path, *, source: str = "") -> AraTheme:
    """Parse and strictly validate a single `.toml` theme file."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Theme TOML must be a table.")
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
