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

from ara.core.a2ui import A2UICapability, Button, Card, Heading, dump_component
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
    st.sampled_from(["background", "surface", "panel", "foreground", "primary", "accent", "success", "warning", "error"]),
)
def test_theme_hex_color_validation_blocks_css_injection(raw_color: str, field_name: str) -> None:
    cleaned = raw_color.strip()
    if HEX_COLOR_RE.match(cleaned):
        theme = AraTheme(name="custom-ok", **{field_name: raw_color})
        css = theme.to_web_css()
        assert cleaned in css
        assert css.count("{") == css.count("}")
    else:
        with pytest.raises(ValidationError):
            AraTheme(name="custom-ok", **{field_name: raw_color})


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
    render_fn = toolset.tools["render_surface"].function
    patch_fn = toolset.tools["patch_surface"].function

    class _FakeCtx:
        def __init__(self) -> None:
            self.events: list[object] = []

        async def emit(self, ev: object) -> None:
            self.events.append(ev)

    ctx = _FakeCtx()
    if ":" in surface_id or not surface_id.strip():
        with pytest.raises(ModelRetry):
            asyncio.run(render_fn(ctx, surface_id, components=[{"type": "text", "text": "hi"}]))
        with pytest.raises(ModelRetry):
            asyncio.run(patch_fn(ctx, surface_id, [{"op": "replace", "path": "/title", "value": "x"}]))
    else:
        res = asyncio.run(render_fn(ctx, surface_id, components=[{"type": "text", "text": "hi"}]))
        assert surface_id in res
        assert len(ctx.events) == 1

    # Typed components dump cleanly with camelCase actionId alias.
    dumped = dump_component(
        Card(
            title=surface_id,
            children=[Heading(text=surface_id), Button(label="Go", action_id="go")],
        )
    )
    assert dumped["type"] == "card"
    assert dumped["children"][1]["actionId"] == "go"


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
