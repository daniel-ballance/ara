"""Unified TOML theme files: loading, discovery precedence, and built-in shadowing protection.

Value-level validation (hex colors, slugs, dual-mode `light-dark()` CSS, Textual variants) is
property-tested in `test_extensions_properties.py`; this module covers the file/discovery layer.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ara.themes import BUILTIN_THEME_NAMES, discover_themes, load_theme_file


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate user-level theme dirs (`~/.ara/themes`) from the real home directory."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


def _write(directory: Path, name: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.toml"
    path.write_text(body, encoding="utf-8")
    return path


def test_single_mode_theme_file_compiles_to_web_css_and_textual(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "nord-frost",
        'name = "nord-frost"\nlabel = "Nord Frost"\ndark = true\n'
        'background = "#2e3440"\nsurface = "#3b4252"\nforeground = "#eceff4"\naccent = "#88c0d0"\n',
    )
    theme = load_theme_file(path, source="workspace")
    assert not theme.is_dual_mode
    assert theme.supported_modes == ("dark",)
    css = theme.to_web_css()
    assert "@layer presets" in css
    assert ":root[data-preset='nord-frost']" in css
    assert "color-scheme: dark;" in css
    assert "--canvas: #2e3440;" in css
    assert theme.to_textual_kwargs()["background"] == "#2e3440"
    assert [v["name"] for v in theme.to_textual_variants()] == ["nord-frost"]


def test_dual_mode_tables_and_filename_default_name(tmp_path: Path) -> None:
    """`[dark]` / `[light]` TOML tables load as a dual-mode theme; a missing `name` uses the file stem."""
    path = _write(
        tmp_path,
        "atom-one",
        '[dark]\nbackground = "#282c34"\naccent = "#528bff"\n'
        '[light]\nbackground = "#fafafa"\naccent = "#526fff"\n',
    )
    theme = load_theme_file(path)
    assert theme.name == "atom-one"
    assert theme.is_dual_mode
    assert theme.supported_modes == ("light", "dark")


def test_discovery_rejects_injection_and_builtin_shadowing_and_prefers_workspace(
    tmp_path: Path, home: Path
) -> None:
    workspace = tmp_path / "proj"
    ws_themes = workspace / ".ara" / "themes"
    user_themes = home / ".ara" / "themes"

    _write(ws_themes, "nord", 'name = "nord"\nbackground = "#2e3440"\n')
    _write(user_themes, "nord", 'name = "nord"\nbackground = "#000000"\n')
    _write(user_themes, "solar", 'name = "solar"\nbackground = "#fdf6e3"\n')
    # CSS injection in a value is reported as an error, never loaded.
    _write(ws_themes, "evil-color", 'name = "evil-color"\nbackground = "#000; } body { background: red }"\n')
    # Built-in names can never be shadowed by workspace (or user) themes.
    for reserved in BUILTIN_THEME_NAMES:
        _write(ws_themes, reserved, f'name = "{reserved}"\nbackground = "#000000"\n')

    found, errors = discover_themes(workspace, include_packages=False)

    assert set(found) == {"nord", "solar"}
    assert found["nord"].source == "workspace"
    assert found["nord"].to_textual_kwargs()["background"] == "#2e3440"
    assert found["solar"].source == "user"
    error_files = {Path(path).stem for path, _ in errors}
    assert error_files == {"evil-color", *BUILTIN_THEME_NAMES}
