"""Unit, API, plugin, and Hypothesis property tests for Declarative Canvas Templates."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from ara.core.canvas import (
    CanvasError,
    ThreadSurfaceState,
)
from ara.core.canvas_templates import (
    CanvasTemplateError,
    CanvasTemplateSpec,
    CanvasTemplateTile,
    discover_canvas_templates,
    load_canvas_template_file,
    resolve_template_tiles_and_data,
    save_canvas_template_file,
    search_canvas_templates,
)


def _simple_components(text_path: str = "/headline", *, with_button: bool = False) -> list[dict[str, Any]]:
    children = ["heading"]
    comps: list[dict[str, Any]] = [
        {"id": "root", "component": "Column", "children": children},
        {"id": "heading", "component": "Text", "text": {"@path": text_path}},
    ]
    if with_button:
        children.append("btn")
        comps.extend(
            [
                {"id": "btn_label", "component": "Text", "text": "Bump"},
                {
                    "id": "btn",
                    "component": "Button",
                    "child": "btn_label",
                    "action": {"event": {"name": "bump"}},
                },
            ]
        )
    return comps


_BUMP_HANDLER = """\
def handle_action(action, state, context):
    if action == "bump":
        nxt = dict(state)
        nxt["count"] = int(nxt.get("count", 0)) + 1
        return {"data_model": nxt, "message": "Bumped"}
    return None
"""


# ── Schema, Validation & Discovery ───────────────────────────────────────────


def test_soup_to_nuts_template_load_and_validate(tmp_path: Path) -> None:
    canvases_dir = tmp_path / ".ara" / "canvases"
    canvases_dir.mkdir(parents=True)
    spec = CanvasTemplateSpec(
        name="roi-calc",
        title="ROI Calculator",
        description="Interactive soup-to-nuts sizing calculator.",
        tags=["finance", "Calculator"],
        tiles=[
            CanvasTemplateTile(
                id="summary",
                title="Summary",
                size="wide",
                components=_simple_components(with_button=True),
                data_model={"headline": "Ready out of the box", "count": 1},
                handler_code=_BUMP_HANDLER,
            ),
            CanvasTemplateTile(
                id="notes",
                title="Notes",
                size="compact",
                components=_simple_components("/body"),
                data_model={"body": "All defaults baked in."},
            ),
        ],
    )
    saved = save_canvas_template_file(spec, scope="workspace", workspace_dir=tmp_path)
    assert saved == canvases_dir / "roi-calc.yaml"
    yaml_text = saved.read_text(encoding="utf-8")
    # Multiline handler_code must serialize as literal block (`|`) for readability.
    assert "handler_code: |" in yaml_text

    loaded = load_canvas_template_file(saved, source="workspace")
    assert loaded.spec.name == "roi-calc"
    assert loaded.spec.tags == ["finance", "calculator"]
    assert loaded.ready_out_of_box is True
    assert loaded.has_handlers is True
    assert loaded.has_inputs is False


def test_discovery_precedence_and_error_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "home"
    ws = tmp_path / "repo"
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    # User template
    user_spec = CanvasTemplateSpec(
        name="board",
        title="User Board",
        tiles=[CanvasTemplateTile(id="t1", components=_simple_components(), data_model={"headline": "user"})],
    )
    save_canvas_template_file(user_spec, scope="user")

    # Workspace template with same name must win precedence
    ws_spec = CanvasTemplateSpec(
        name="board",
        title="Workspace Board",
        tags=["project"],
        tiles=[CanvasTemplateTile(id="t1", components=_simple_components(), data_model={"headline": "ws"})],
    )
    save_canvas_template_file(ws_spec, scope="workspace", workspace_dir=ws)

    # Broken sibling file must be collected as error without breaking valid templates
    bad_file = ws / ".ara" / "canvases" / "broken.yaml"
    bad_file.write_text("version: 1\nname: broken\ntiles:\n  - id: bad\n    components: []\n", encoding="utf-8")

    templates, errors = discover_canvas_templates(ws, include_packages=False)
    assert "board" in templates
    assert templates["board"].source == "workspace"
    assert templates["board"].spec.title == "Workspace Board"
    assert len(errors) == 1
    assert "broken.yaml" in errors[0].source

    hits = search_canvas_templates(templates, query="workspace", tag="project")
    assert [h.name for h in hits] == ["board"]


def test_invalid_template_names_and_monty_syntax_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        CanvasTemplateSpec(
            name="../escape",
            tiles=[CanvasTemplateTile(id="t1", components=_simple_components())],
        )

    bad_handler = CanvasTemplateSpec(
        name="bad-py",
        tiles=[
            CanvasTemplateTile(
                id="t1",
                components=_simple_components(),
                handler_code="def wrong_name(): pass",
            )
        ],
    )
    with pytest.raises(CanvasError):
        save_canvas_template_file(bad_handler, scope="workspace", workspace_dir=tmp_path)


def test_data_resolution_single_tile_shorthand_and_schema() -> None:
    single = CanvasTemplateSpec(
        name="single-kpi",
        inputs_schema={
            "type": "object",
            "properties": {"headline": {"type": "string"}},
            "required": ["headline"],
        },
        tiles=[
            CanvasTemplateTile(
                id="kpi",
                components=_simple_components(),
                data_model={"headline": "", "nested": {"a": 1, "b": 2}},
            )
        ],
    )
    # Missing required field fails cleanly
    with pytest.raises(CanvasTemplateError) as exc_info:
        resolve_template_tiles_and_data(single, data=None)
    assert exc_info.value.code == "invalid_inputs"

    # Flat shorthand merges deeply onto tile defaults
    resolved = resolve_template_tiles_and_data(
        single,
        data={"headline": "Q4 Revenue", "nested": {"b": 99}},
    )
    assert len(resolved) == 1
    _tile, merged = resolved[0]
    assert merged == {"headline": "Q4 Revenue", "nested": {"a": 1, "b": 99}}

    # Multi-tile template rejects unknown tile ids
    multi = CanvasTemplateSpec(
        name="multi",
        tiles=[
            CanvasTemplateTile(id="a", components=_simple_components()),
            CanvasTemplateTile(id="b", components=_simple_components()),
        ],
    )
    with pytest.raises(CanvasTemplateError) as exc_info:
        resolve_template_tiles_and_data(multi, data={"nonexistent": {"x": 1}})
    assert exc_info.value.code == "invalid_inputs"


def test_apply_template_append_suffixes_collisions() -> None:
    state = ThreadSurfaceState(thread_id="t1")
    state, _, _, _ = state.render_surface(
        surface_id="summary",
        target="canvas",
        owner_kind="model",
        actor="model",
        components=_simple_components(),
        data_model={"headline": "first"},
    )
    nxt, commit, created = state.apply_template(
        tiles=[
            {"id": "summary", "components": _simple_components(), "data_model": {"headline": "second"}},
            {"id": "summary-2", "components": _simple_components(), "data_model": {"headline": "third"}},
        ],
        owner_kind="model",
        actor="user",
        mode="append",
        on_conflict="suffix",
    )
    assert commit.op == "apply_template"
    assert len({r.surface_id for r in nxt.active_canvas_records()}) == 3
    assert len(created) == 2
