"""Hypothesis property tests for Ara extension, theme, trust, and A2UI surface invariants."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st
from pydantic import ValidationError
from pydantic_ai import ModelRetry

from ara.core.a2ui import (
    A2UICapability,
    BASIC_CATALOG_ID,
    build_create_surface,
    ui,
)
from ara.settings import _PROTECTED_DOTENV_KEYS, load_dotenv_into_environ
from ara.themes import BUILTIN_THEME_NAMES, HEX_COLOR_RE, THEME_SLUG_RE, AraTheme

bounded = settings(
    max_examples=100,
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)


@bounded
@given(st.text(max_size=64))
def test_theme_slug_validation_strict_and_never_shadows_builtins(raw_name: str) -> None:
    cleaned = raw_name.strip().lower()
    valid = bool(THEME_SLUG_RE.match(cleaned)) and cleaned not in BUILTIN_THEME_NAMES
    if valid:
        theme = AraTheme(name=raw_name)
        assert theme.name == cleaned
        css = theme.to_web_css()
        assert f"[data-preset='{cleaned}']" in css
        assert css.count("{") == css.count("}")
        assert "@layer presets {" in css
    else:
        with pytest.raises(ValidationError):
            AraTheme(name=raw_name)


@bounded
@given(
    st.text(alphabet="0123456789abcdefABCDEF#;{}() \n\r\"'/", max_size=24),
    st.sampled_from(["background", "surface", "panel", "foreground", "primary", "accent", "success", "warning", "error", "code_bg"]),
    st.sampled_from(["flat", "dark", "light"]),
)
def test_theme_hex_color_validation_blocks_css_injection(
    raw_color: str, field_name: str, placement: str
) -> None:
    cleaned = raw_color.strip()
    if placement == "flat":
        kwargs: dict[str, object] = {field_name: raw_color}
    elif placement == "dark":
        kwargs = {"dark": {field_name: raw_color}, "light": {"background": "#ffffff"}}
    else:
        kwargs = {"light": {field_name: raw_color}, "dark": {"background": "#111111"}}

    if HEX_COLOR_RE.match(cleaned):
        theme = AraTheme(name="custom-ok", **kwargs)
        css = theme.to_web_css()
        assert css.count("{") == css.count("}")
        if field_name in {"background", "surface", "foreground", "accent", "success", "warning", "error", "code_bg"}:
            assert cleaned in css
        if placement != "flat":
            assert theme.is_dual_mode
            assert "light-dark(" in css
            assert "color-scheme:" not in css
    else:
        with pytest.raises(ValidationError):
            AraTheme(name="custom-ok", **kwargs)


_HEX6 = st.from_regex(r"^#[0-9a-fA-F]{6}$", fullmatch=True)


@bounded
@given(_HEX6, _HEX6, _HEX6, _HEX6)
def test_dual_mode_theme_emits_light_dark_css_and_both_textual_variants(
    light_bg: str, dark_bg: str, light_accent: str, dark_accent: str
) -> None:
    theme = AraTheme(
        name="dual-prop",
        label="Dual Prop",
        light={"background": light_bg, "accent": light_accent},
        dark={"background": dark_bg, "accent": dark_accent},
    )
    assert theme.is_dual_mode
    assert theme.supported_modes == ("light", "dark")
    css = theme.to_web_css()
    assert f"--canvas: light-dark({light_bg}, {dark_bg});" in css
    assert f"--accent: light-dark({light_accent}, {dark_accent});" in css
    assert "color-scheme:" not in css
    assert css.count("{") == css.count("}")

    meta = theme.to_web_metadata()
    assert meta["modes"] == ["light", "dark"]
    assert meta["seeds"]["--canvas"] == f"light-dark({light_bg}, {dark_bg})"

    variants = theme.to_textual_variants()
    assert [v["name"] for v in variants] == ["dual-prop-dark", "dual-prop-light"]
    assert variants[0]["dark"] is True and variants[0]["background"] == dark_bg
    assert variants[1]["dark"] is False and variants[1]["background"] == light_bg


@bounded
@given(
    st.one_of(
        st.text(alphabet="abc123:-_ ", max_size=24),
        st.tuples(st.text(alphabet="abc", min_size=1, max_size=6), st.text(alphabet="xyz", min_size=1, max_size=6)).map(
            lambda p: f"{p[0]}:{p[1]}"
        ),
    )
)
def test_model_surface_ids_reject_colon_namespace_spoofing(surface_id: str) -> None:
    cap = A2UICapability()
    toolset = cap.get_toolset()
    assert toolset is not None
    create_fn = toolset.tools["a2ui_create_surface"].function
    update_comp_fn = toolset.tools["a2ui_update_components"].function
    update_data_fn = toolset.tools["a2ui_update_data_model"].function
    delete_fn = toolset.tools["a2ui_delete_surface"].function

    class _FakeCtx:
        def __init__(self) -> None:
            self.events: list[object] = []

        async def emit(self, ev: object) -> None:
            self.events.append(ev)

    ctx = _FakeCtx()
    valid_components = [{"id": "root", "component": "Text", "text": "hi"}]
    if ":" in surface_id or not surface_id.strip():
        with pytest.raises(ModelRetry):
            asyncio.run(create_fn(ctx, surface_id, components=valid_components))
        with pytest.raises(ModelRetry):
            asyncio.run(update_comp_fn(ctx, surface_id, components=valid_components))
        with pytest.raises(ModelRetry):
            asyncio.run(update_data_fn(ctx, surface_id, value=1, path="/x"))
        with pytest.raises(ModelRetry):
            asyncio.run(delete_fn(ctx, surface_id))
    else:
        res = asyncio.run(create_fn(ctx, surface_id, components=valid_components))
        assert surface_id in res.return_value
        assert len(ctx.events) == 1


def test_basic_catalog_builder_emits_validated_flat_v1_wire_message() -> None:
    """Official Basic Catalog v1.0 builder produces spec-validated flat wire JSON (single fixed example)."""
    msg = build_create_surface(
        "demo-flat",
        root=ui.Card(
            child=ui.Column(
                children=[
                    ui.Text(text="Status", variant="body"),
                    ui.Slider(label="Progress", min=0, max=3, value=1.5),
                    ui.Button(
                        child=ui.Text(text="Go"),
                        action=ui.Action(event=ui.ActionEvent(name="go")),
                    ),
                ]
            )
        ),
    )
    assert msg["version"] == "1.0"
    cs = msg["createSurface"]
    assert cs["catalogId"] == BASIC_CATALOG_ID
    by_id = {c["id"]: c for c in cs["components"]}
    assert by_id["root"]["component"] == "Card"
    slider = next(c for c in cs["components"] if c["component"] == "Slider")
    assert slider["value"] == 1.5
    btn = next(c for c in cs["components"] if c["component"] == "Button")
    assert btn["action"]["event"]["name"] == "go"


@bounded
@given(
    st.sampled_from(sorted(_PROTECTED_DOTENV_KEYS) + ["UV_INDEX_URL", "UV_PYTHON", "UV_CACHE_DIR"]),
    st.text(alphabet=st.characters(min_codepoint=33, max_codepoint=126, blacklist_characters="\"'\\#\n\r"), min_size=1, max_size=24),
)
def test_workspace_dotenv_never_injects_protected_host_keys(key: str, value: str) -> None:
    with TemporaryDirectory() as directory:
        ws = Path(directory)
        (ws / ".env").write_text(f"{key}={value}\nARA_SAFE_TEST_VAR=ok\n", encoding="utf-8")
        prev_cwd = Path.cwd()
        prev_val = os.environ.pop(key, None)
        prev_safe = os.environ.pop("ARA_SAFE_TEST_VAR", None)
        try:
            os.chdir(ws)
            load_dotenv_into_environ()
            assert key not in os.environ
            assert os.environ.get("ARA_SAFE_TEST_VAR") == "ok"
        finally:
            os.chdir(prev_cwd)
            os.environ.pop("ARA_SAFE_TEST_VAR", None)
            if prev_safe is not None:
                os.environ["ARA_SAFE_TEST_VAR"] = prev_safe
            if prev_val is not None:
                os.environ[key] = prev_val


@bounded
@given(
    st.one_of(st.sampled_from(["", " ", "valid\nid", "ext:board"]), st.integers(65, 200).map(lambda n: "a" * n)),
    st.sampled_from(["__proto__", "constructor", "prototype"]),
    st.integers(),
)
def test_mounted_canvas_tools_reject_unsafe_ids_and_nested_keys(surface_id, key, value) -> None:
    from pydantic_ai import Agent
    from ara.core import AraRuntime

    async def run(workspace):
        runtime = AraRuntime(Agent(), workspace_dir=workspace, allow_extensions=False)
        tools = runtime._build_canvas_capability(runtime.thread_id).get_toolset().tools
        render = tools["render_surface"].function
        update = tools["update_surface"].function
        components = [{"id": "root", "component": "Text", "text": "Safe"}]
        assert (await render(None, surface_id, "canvas", components)).code in {
            "invalid_surface_id", "reserved_namespace",
        }
        bad = {"items": [{key: value}]}
        assert (await render(None, "board", "canvas", components, data_model=bad)).code == "invalid_payload"

        class Context:
            async def emit(self, event):
                pass

        assert (await render(Context(), "board", "canvas", components)).ok
        assert (await update(None, "board", 1, data_model=bad)).code == "invalid_payload"
        await runtime.aclose()

    with TemporaryDirectory() as directory:
        asyncio.run(run(Path(directory)))
