"""Tests and Hypothesis property suite for Ara's server-owned Dynamic Canvas."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic_core import to_json

from ara.core.canvas import (
    CanvasError,
    ExtensionBinding,
    ThreadSurfaceState,
)


_surface_names = st.from_regex(r"[a-z][a-z0-9_-]{0,12}", fullmatch=True)
_sizes = st.sampled_from(["compact", "normal", "wide"])
_targets = st.sampled_from(["inline", "canvas"])
_text_vals = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789 _-.,!", min_size=1, max_size=40)


def _v1_text(text: str, cid: str = "root") -> dict[str, Any]:
    return {"id": cid, "component": "Text", "text": text}


def _v1_column(texts: list[str]) -> list[dict[str, Any]]:
    ids = [f"t{i}" for i in range(len(texts))]
    return [
        {"id": "root", "component": "Column", "children": ids},
        *[{"id": cid, "component": "Text", "text": t} for cid, t in zip(ids, texts, strict=True)],
    ]


def _render_model(state: ThreadSurfaceState, sid: str, **kwargs: Any):
    return state.render_surface(
        surface_id=sid, owner_kind="model", actor="model",
        components=[_v1_text("Safe")], **kwargs,
    )


@settings(max_examples=100, derandomize=True)
@given(
    sid=_surface_names,
    title=_text_vals,
    texts=st.lists(_text_vals, min_size=1, max_size=5),
    new_title=_text_vals,
)
def test_property_inline_surfaces_are_strictly_immutable(
    sid: str, title: str, texts: list[str], new_title: str
) -> None:
    """Inline surfaces NEVER mutate content in place; update always fails with `inline_frozen`."""
    comps = _v1_column(texts)
    state = ThreadSurfaceState(thread_id="t-prop")
    state, commit, rec, _ = state.render_surface(
        surface_id=sid,
        target="inline",
        owner_kind="model",
        actor="model",
        title=title,
        components=comps,
    )
    assert commit is not None
    before_hash = to_json(rec.payload.model_dump(mode="json"))

    with pytest.raises(CanvasError) as exc_info:
        state.update_surface(
            surface_ref=sid,
            actor="model",
            expected_content_rev=rec.content_rev,
            title=new_title,
        )
    assert exc_info.value.code == "inline_frozen"
    after_hash = to_json(state.surfaces[rec.instance_id].payload.model_dump(mode="json"))
    assert before_hash == after_hash

    # Recording a user interaction outside frozen payload also preserves content hash & content_rev.
    state2, icommit = state.record_interaction(
        instance_id=rec.instance_id,
        action_id="go",
        label="Go",
        status="sent",
    )
    assert icommit is not None
    assert state2.surfaces[rec.instance_id].content_rev == 1
    assert to_json(state2.surfaces[rec.instance_id].payload.model_dump(mode="json")) == before_hash


@settings(max_examples=100, derandomize=True)
@given(
    ops=st.lists(
        st.one_of(
            st.tuples(st.just("render"), _surface_names, _targets, _sizes, _text_vals),
            st.tuples(st.just("promote"), _surface_names, _sizes),
            st.tuples(st.just("update"), _surface_names, _text_vals),
            st.tuples(st.just("remove"), _surface_names),
        ),
        min_size=1,
        max_size=20,
    )
)
def test_property_layout_order_is_exact_permutation_and_no_canvas_to_inline(ops: list[Any]) -> None:
    """Across arbitrary op sequences, `layout.order` is always a duplicate-free permutation
    of active Canvas `instance_id`s, `canvas_rev` is strictly monotonic, and no surface ever
    transitions from `canvas` back to `inline`."""
    state = ThreadSurfaceState(thread_id="t-seq")
    ever_canvas: set[str] = set()

    for op in ops:
        prev_rev = state.canvas_rev
        try:
            if op[0] == "render":
                _, sid, target, size, title = op
                nxt, commit, rec, _ = state.render_surface(
                    surface_id=sid,
                    target=target,
                    owner_kind="model",
                    actor="model",
                    title=title,
                    components=[_v1_text(title)],
                    size=size,
                )
                state = nxt
                if commit is not None:
                    assert state.canvas_rev == prev_rev + 1
                if rec.placement == "canvas":
                    ever_canvas.add(rec.instance_id)
            elif op[0] == "promote":
                _, sid, size = op
                nxt, commit, rec, _ = state.promote_surface(
                    surface_ref=sid, actor="model", size=size
                )
                state = nxt
                if commit is not None:
                    assert state.canvas_rev == prev_rev + 1
                ever_canvas.add(rec.instance_id)
            elif op[0] == "update":
                _, sid, new_title = op
                active = state.get_active(sid)
                exp_rev = active.content_rev if active else 1
                nxt, commit, _rec = state.update_surface(
                    surface_ref=sid,
                    actor="model",
                    expected_content_rev=exp_rev,
                    title=new_title,
                )
                state = nxt
                assert state.canvas_rev == prev_rev + 1
            elif op[0] == "remove":
                _, sid = op
                nxt, commit, _rec, _undo = state.remove_surface(surface_ref=sid, actor="model")
                state = nxt
                if commit is not None:
                    assert state.canvas_rev == prev_rev + 1
        except CanvasError:
            pass

        # Invariant 1: layout.order has no duplicates and equals exact set of active canvas ids.
        assert len(state.layout.order) == len(set(state.layout.order))
        active_canvas_ids = {
            iid for iid, rec in state.surfaces.items() if rec.placement == "canvas"
        }
        assert set(state.layout.order) == active_canvas_ids

        # Invariant 2: no tile that ever reached Canvas ever returns to inline.
        for iid in ever_canvas:
            if iid in state.surfaces:
                assert state.surfaces[iid].placement != "inline"


@settings(max_examples=100, derandomize=True)
@given(
    prefix=_surface_names,
    local=_surface_names,
)
def test_property_model_cannot_touch_extension_surfaces(prefix: str, local: str) -> None:
    """Model ops never create, update, promote, or remove `:`-namespaced extension surfaces."""
    ext_sid = f"{prefix}:{local}"
    state = ThreadSurfaceState(thread_id="t-ext")
    binding = ExtensionBinding(
        extension_name=prefix,
        runtime_id="rt-1",
        ext_instance_uid="uid-1",
        generation_id=1,
        declared_actions=["run"],
    )

    with pytest.raises(CanvasError) as exc1:
        state.render_surface(
            surface_id=ext_sid,
            target="canvas",
            owner_kind="model",
            actor="model",
            title="Spoof",
            components=[],
        )
    assert exc1.value.code == "reserved_namespace"

    state, _c, rec, _ = state.render_surface(
        surface_id=ext_sid,
        target="canvas",
        owner_kind="extension",
        actor="extension",
        title="Legit",
        components=[_v1_text("ok")],
        extension_binding=binding,
    )

    with pytest.raises(CanvasError) as exc2:
        state.update_surface(surface_ref=ext_sid, actor="model", expected_content_rev=1, title="Hack")
    assert exc2.value.code == "not_owner"

    with pytest.raises(CanvasError) as exc3:
        state.remove_surface(surface_ref=ext_sid, actor="model")
    assert exc3.value.code == "not_owner"


@settings(max_examples=100, derandomize=True, deadline=None)
@given(st.sampled_from(["__proto__", "constructor", "prototype"]), st.integers(0, 4), _text_vals)
def test_canvas_data_model_accepts_only_safe_json(key: str, depth: int, value: str) -> None:
    state, _, _, _ = _render_model(ThreadSurfaceState(thread_id="data"), "safe", target="canvas")
    for invalid in ({key: value}, {"object": object()}):
        model = invalid
        for _ in range(depth):
            model = {"nested": [model]}
        with pytest.raises(CanvasError) as render_error:
            _render_model(state, "invalid", target="canvas", data_model=model)
        assert render_error.value.code == "invalid_payload"
        for update in ({"data_model": model}, {"data_model_path": "/field", "data_model_value": model}):
            with pytest.raises(CanvasError) as update_error:
                state.update_surface(surface_ref="safe", actor="model", **update)
            assert update_error.value.code == "invalid_payload"
    for replacement in (value, None):
        with pytest.raises(CanvasError) as path_error:
            state.update_surface(
                surface_ref="safe", actor="model", data_model_path=f"/nested/{key}",
                data_model_value=replacement,
            )
        assert path_error.value.code == "invalid_payload"


@settings(max_examples=100, derandomize=True, deadline=None)
@given(st.integers(1, 4), st.lists(_text_vals, min_size=3, max_size=7), st.data())
def test_turn_fork_preserves_all_retained_checkpoint_payloads(start: int, titles: list[str], data) -> None:
    state = ThreadSurfaceState(thread_id="source")
    state, _, _, _ = _render_model(state, "live", target="canvas", title="Title " + titles[0])
    state, _, _, _ = _render_model(state, "removed", target="canvas")
    state = state.record_turn_checkpoint(start)
    for turn, title in enumerate(titles[1:], start + 1):
        state, _, _ = state.update_surface(surface_ref="live", actor="model", title="Title " + title)
        if turn == start + 1:
            state, _, _, _ = state.remove_surface(surface_ref="removed", actor="model")
        state = state.record_turn_checkpoint(turn)
    assert state.fork_for_thread("empty", turn_index=start - 1).to_client_projection()["surfaces"] == []
    k2 = data.draw(st.integers(start + 1, start + len(titles) - 1))
    k1 = data.draw(st.integers(start, k2))
    child = state.fork_for_thread("child", turn_index=k2)
    grandchild = child.fork_for_thread("grandchild", turn_index=k1)
    assert grandchild.get_active("live").payload.title == ("Title " + titles[k1 - start]).strip()
    assert (grandchild.get_active("removed") is not None) == (k1 == start)
    rebased = state.clear_turn_checkpoints(rebase_turn_index=3)
    assert rebased.fork_for_thread("rebased", turn_index=0).get_active("live").payload == state.get_active("live").payload


@settings(max_examples=100, derandomize=True, deadline=None)
@given(_surface_names, st.text(alphabet="aβ'\n\r\t\v\u2028\x1b", min_size=1, max_size=180))
def test_manifest_lines_are_bounded_and_surface_ids_cannot_add_lines(sid: str, text: str) -> None:
    token = "long" * 200 + text
    state, _, record, _ = _render_model(
        ThreadSurfaceState(thread_id="manifest"), sid, target="canvas", title=token, data_model={token: 1},
    )
    # Persisted legacy records may have component IDs outside the current authoring contract.
    record.payload.components[0]["id"] = token
    lines = state.format_agent_manifest().splitlines()
    assert len(lines) == 3
    assert len(lines[1]) <= 512
    for invalid in (sid + "\n" + text, "a" * 100_000):
        with pytest.raises(CanvasError) as err:
            _render_model(state, invalid, target="canvas")
        assert err.value.code == "invalid_surface_id"
