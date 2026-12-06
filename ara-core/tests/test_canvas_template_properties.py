"""Unit, API, plugin, and Hypothesis property tests for Declarative Canvas Templates."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings as hyp_settings, strategies as st

from ara.core.canvas import (
    A2UIPayload,
    CanvasError,
    ExtensionBinding,
    ThreadSurfaceState,
    TranscriptAnchor,
)
from ara.core.canvas_templates import (
    CanvasTemplateSpec,
    dump_canvas_template_yaml,
    export_canvas_state_to_template,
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


_TILE_SPEC_ST = st.fixed_dictionaries(
    {
        "size": st.sampled_from(["compact", "normal", "wide"]),
        "headline": st.text(min_size=1, max_size=40),
        "count": st.integers(min_value=-1000, max_value=1000),
        "with_handler": st.booleans(),
    }
)


def test_apply_template_replace_preserves_extension_and_inline_surfaces() -> None:
    state = ThreadSurfaceState(thread_id="t1")
    # 1. Existing model Canvas tile
    state, _, old_model, _ = state.render_surface(
        surface_id="old-tile",
        target="canvas",
        owner_kind="model",
        actor="model",
        components=_simple_components(),
        data_model={"headline": "old"},
    )
    # 2. Existing inline card
    state, _, inline_rec, _ = state.render_surface(
        surface_id="inline-card",
        target="inline",
        owner_kind="model",
        actor="model",
        components=_simple_components(),
        data_model={"headline": "stay"},
        anchor=TranscriptAnchor(tool_call_id="tc1", ordinal=0, turn_index=0),
    )
    # 3. Existing plugin-owned Canvas tile
    ext_binding = ExtensionBinding(
        extension_name="checks",
        runtime_id="rt1",
        ext_instance_uid="ext1",
        generation_id=1,
    )
    state, _, ext_rec, _ = state.render_surface(
        surface_id="checks:status",
        target="canvas",
        owner_kind="extension",
        actor="extension",
        components=_simple_components(),
        data_model={"headline": "plugin"},
        extension_binding=ext_binding,
    )

    nxt, commit, created = state.apply_template(
        tiles=[
            {
                "id": "overview",
                "title": "Overview",
                "size": "wide",
                "components": _simple_components(),
                "data_model": {"headline": "Fresh"},
            },
            {
                "id": "details",
                "title": "Details",
                "size": "compact",
                "components": _simple_components(),
                "data_model": {"headline": "More"},
            },
        ],
        owner_kind="model",
        actor="user",
        mode="replace",
    )

    assert commit.op == "apply_template"
    assert commit.canvas_rev == state.canvas_rev + 1
    assert len(created) == 2
    assert [r.surface_id for r in created] == ["overview", "details"]
    assert old_model.instance_id not in nxt.surfaces or nxt.surfaces[old_model.instance_id].placement == "removed"
    assert any(
        s.instance_id == old_model.instance_id and s.placement == "removed"
        for s in (commit.surfaces or [])
    )
    assert nxt.surfaces[inline_rec.instance_id].placement == "inline"
    assert nxt.surfaces[ext_rec.instance_id].placement == "canvas"
    assert [r.surface_id for r in nxt.active_canvas_records()] == ["checks:status", "overview", "details"]


def test_apply_template_atomic_rollback_on_failure() -> None:
    state = ThreadSurfaceState(thread_id="t1")
    state, _, existing, _ = state.render_surface(
        surface_id="keep-me",
        target="canvas",
        owner_kind="model",
        actor="model",
        components=_simple_components(),
        data_model={"headline": "intact"},
    )
    before_rev = state.canvas_rev

    # Second tile has invalid A2UI payload -> entire batch must fail without touching `state`.
    with pytest.raises(CanvasError):
        state.apply_template(
            tiles=[
                {"id": "good", "components": _simple_components()},
                {"id": "bad", "components": [{"id": "not_root", "component": "Text", "text": "x"}]},
            ],
            owner_kind="model",
            actor="model",
            mode="replace",
        )
    assert state.canvas_rev == before_rev
    assert state.surfaces[existing.instance_id].placement == "canvas"
    assert [r.surface_id for r in state.active_canvas_records()] == ["keep-me"]


@hyp_settings(max_examples=50, deadline=None)
def _destination_with_existing_tiles():
    # Apply onto a destination thread that ALREADY has an extension tile and an inline card
    dst = ThreadSurfaceState(thread_id="dst")
    dst, _, dst_ext, _ = dst.render_surface(
        surface_id="ext:keep",
        target="canvas",
        owner_kind="extension",
        actor="extension",
        components=_simple_components(),
        data_model={"headline": "keep"},
        extension_binding=ExtensionBinding(
            extension_name="ext", runtime_id="rt", ext_instance_uid="u1", generation_id=1
        ),
    )
    dst, _, dst_inline, _ = dst.render_surface(
        surface_id="inline-keep",
        target="inline",
        owner_kind="model",
        actor="model",
        components=_simple_components(),
        data_model={"headline": "inline-keep"},
        anchor=TranscriptAnchor(tool_call_id="tc2", ordinal=0, turn_index=0),
    )
    dst, _, dst_old_model, _ = dst.render_surface(
        surface_id="old-model",
        target="canvas",
        owner_kind="model",
        actor="model",
        components=_simple_components(),
        data_model={"headline": "old"},
    )

    return dst, dst_ext, dst_inline, dst_old_model


@hyp_settings(max_examples=50, derandomize=True, deadline=None)
@given(
    tile_specs=st.lists(_TILE_SPEC_ST, min_size=1, max_size=5),
    include_ext_tile=st.booleans(),
    include_inline_card=st.booleans(),
)
def test_property_export_apply_roundtrip_and_isolation(
    tile_specs: list[dict[str, Any]],
    include_ext_tile: bool,
    include_inline_card: bool,
) -> None:
    """Exporting any model-owned Canvas to YAML and re-applying preserves exact structure & data,
    while replace-mode application never retires extension tiles or inline cards."""
    src = ThreadSurfaceState(thread_id="src")
    for idx, spec in enumerate(tile_specs):
        src, _, _, _ = src.render_surface(
            surface_id=f"tile-{idx}",
            target="canvas",
            owner_kind="model",
            actor="model",
            title=f"Tile {idx}",
            components=_simple_components(with_button=spec["with_handler"]),
            data_model={"headline": spec["headline"], "count": spec["count"]},
            size=spec["size"],
            handler_code=_BUMP_HANDLER if spec["with_handler"] else None,
        )
    if include_ext_tile:
        src, _, _, _ = src.render_surface(
            surface_id="ext:live",
            target="canvas",
            owner_kind="extension",
            actor="extension",
            components=_simple_components(),
            data_model={"headline": "ext"},
            extension_binding=ExtensionBinding(
                extension_name="ext", runtime_id="rt", ext_instance_uid="u1", generation_id=1
            ),
        )
    if include_inline_card:
        src, _, _, _ = src.render_surface(
            surface_id="inline-0",
            target="inline",
            owner_kind="model",
            actor="model",
            components=_simple_components(),
            data_model={"headline": "frozen"},
            anchor=TranscriptAnchor(tool_call_id="tc", ordinal=0, turn_index=0),
        )

    exported = export_canvas_state_to_template(src, name="roundtrip", include_data=True)
    assert len(exported.spec.tiles) == len(tile_specs)
    assert exported.skipped_extension_tiles == (["ext:live"] if include_ext_tile else [])

    # Round-trip through YAML serialization
    import yaml

    parsed = yaml.safe_load(dump_canvas_template_yaml(exported.spec))
    reloaded = CanvasTemplateSpec.model_validate(parsed)

    dst, dst_ext, dst_inline, dst_old_model = _destination_with_existing_tiles()

    tile_inputs = [
        {
            "surface_id": t.id,
            "title": t.title,
            "size": t.size,
            "catalog_id": t.catalog_id,
            "components": t.components,
            "data_model": t.data_model,
            "handler_code": t.handler_code,
            "send_data_model": t.send_data_model,
        }
        for t in reloaded.tiles
    ]
    nxt, commit, created = dst.apply_template(
        tiles=tile_inputs,
        owner_kind="model",
        actor="user",
        mode="replace",
    )

    assert commit.op == "apply_template"
    assert commit.canvas_rev == dst.canvas_rev + 1
    assert nxt.surfaces[dst_ext.instance_id].placement == "canvas"
    assert nxt.surfaces[dst_inline.instance_id].placement == "inline"
    assert (
        dst_old_model.instance_id not in nxt.surfaces
        or nxt.surfaces[dst_old_model.instance_id].placement == "removed"
    )
    assert any(
        s.instance_id == dst_old_model.instance_id and s.placement == "removed"
        for s in (commit.surfaces or [])
    )
    assert len(created) == len(tile_specs)
    for rec, expected in zip(created, tile_specs, strict=True):
        assert rec.size == expected["size"]
        assert isinstance(rec.payload, A2UIPayload)
        assert rec.payload.data_model == {"headline": expected["headline"], "count": expected["count"]}
        assert bool(rec.payload.handler_code) is expected["with_handler"]


@hyp_settings(max_examples=50, derandomize=True, deadline=None)
@given(
    st.sampled_from(["replace", "append", "new_page"]),
    st.integers(1, 5),
    st.sampled_from(["id", "component", "duplicate"]),
)
def test_invalid_template_batch_never_partially_changes_existing_canvas(mode, count, failure) -> None:
    state, _, _, _ = _destination_with_existing_tiles()
    baseline = state.model_dump(mode="json")
    tiles = [
        {"surface_id": f"good-{index}", "components": _simple_components(), "data_model": {"headline": "ok"}}
        for index in range(count)
    ]
    invalid = {
        "id": {"surface_id": "invalid:tile"},
        "component": {"surface_id": "bad", "components": [{"id": "root", "component": "Unknown"}]},
        "duplicate": {"surface_id": tiles[0]["surface_id"]},
    }[failure]
    bad_tile = {"components": _simple_components(), "data_model": {"headline": "bad"}, **invalid}
    with pytest.raises(CanvasError):
        state.apply_template(tiles=[*tiles, bad_tile], owner_kind="model", actor="user", mode=mode)
    assert state.model_dump(mode="json") == baseline
