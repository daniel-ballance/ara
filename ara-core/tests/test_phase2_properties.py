"""Hypothesis property tests for Phase 2 PageState, Autonomy/ToolPolicy,
SubscriptionCoalescer lifecycle, and backward-compatible ThreadSurfaceState round-trips.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from hypothesis import given, settings, strategies as st

from ara.core.canvas import A2UIPayload, ThreadSurfaceState
from ara.core.canvas.binding_spec import EventSubscriptionSpec, ToolBinding
from ara.core.modules.page_state import (
    MAX_PAGE_STATE_BYTES,
    MAX_PAGE_STATE_DEPTH,
    MAX_PAGE_STATE_SCALAR_CHARS,
    MAX_SELECTION_IDS,
    PageStateStore,
)
from ara.core.modules.policy import AutonomyPolicyController, ToolPolicy, ToolPolicyRule
from ara.core.modules.reactive import SubscriptionCoalescer


_SAFE_KEY = st.from_regex(r"[a-z][a-z0-9_]{0,10}", fullmatch=True)
_SAFE_SCALAR = st.one_of(
    st.integers(min_value=-10_000, max_value=10_000),
    st.booleans(),
    st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_ ", min_size=0, max_size=32),
)


@settings(max_examples=40, deadline=None)
@given(
    ops=st.lists(
        st.one_of(
            st.tuples(st.just("user_sel"), st.lists(st.integers(1, 500), max_size=25, unique=True)),
            st.tuples(st.just("user_active"), st.one_of(st.none(), st.integers(1, 500))),
            st.tuples(st.just("user_filter"), _SAFE_KEY, _SAFE_SCALAR),
            st.tuples(st.just("model_agent"), _SAFE_KEY, _SAFE_SCALAR),
            st.tuples(st.just("user_clear_agent"), _SAFE_KEY, _SAFE_SCALAR),
            st.tuples(st.just("model_forbidden"), st.sampled_from(["/selection", "/activeRecord", "/filters/site"])),
            st.tuples(st.just("user_del_filter"), _SAFE_KEY),
        ),
        min_size=1,
        max_size=30,
    )
)
def test_page_state_monotonic_rev_single_writer_and_taint_invariants(ops: list[tuple[Any, ...]]) -> None:
    store = PageStateStore()
    scope_id = "mod:fleet"
    view_a = "win-1"
    view_b = "win-2"

    # Seed view_b so we prove view_a mutations NEVER leak into view_b (ScopeIsolation).
    store.patch(scope_id, view_b, patch={"/selection": [999]}, writer="user")
    prev_rev = 0
    deltas = []

    for op in ops:
        kind = op[0]
        if kind == "user_sel":
            snap, delta = store.patch(scope_id, view_a, patch={"/selection": op[1]}, writer="user")
            assert snap.page_rev == prev_rev + 1
            prev_rev = snap.page_rev
            deltas.append(delta)
            assert not store.is_path_tainted(scope_id, view_a, "/selection")
        elif kind == "user_active":
            snap, delta = store.patch(scope_id, view_a, patch={"/activeRecord": op[1]}, writer="user")
            assert snap.page_rev == prev_rev + 1
            prev_rev = snap.page_rev
            deltas.append(delta)
        elif kind == "user_filter":
            ptr = f"/filters/{op[1]}"
            snap, delta = store.patch(scope_id, view_a, patch={ptr: op[2]}, writer="user")
            assert snap.page_rev == prev_rev + 1
            prev_rev = snap.page_rev
            deltas.append(delta)
            assert not store.is_path_tainted(scope_id, view_a, ptr)
        elif kind == "model_agent":
            ptr = f"/agent/{op[1]}"
            snap, delta = store.patch(scope_id, view_a, patch={ptr: op[2]}, writer="model")
            assert snap.page_rev == prev_rev + 1
            prev_rev = snap.page_rev
            deltas.append(delta)
            assert store.is_path_tainted(scope_id, view_a, ptr)
        elif kind == "user_clear_agent":
            ptr = f"/agent/{op[1]}"
            snap, delta = store.patch(scope_id, view_a, patch={ptr: op[2]}, writer="user")
            assert snap.page_rev == prev_rev + 1
            prev_rev = snap.page_rev
            deltas.append(delta)
            assert not store.is_path_tainted(scope_id, view_a, ptr)
        elif kind == "model_forbidden":
            before = store.get(scope_id, view_a)
            with pytest.raises(PermissionError):
                store.patch(scope_id, view_a, patch={op[1]: [1, 2]}, writer="model")
            after = store.get(scope_id, view_a)
            assert after.page_rev == before.page_rev and after.data == before.data
        elif kind == "user_del_filter":
            ptr = f"/filters/{op[1]}"
            snap, delta = store.patch(scope_id, view_a, deletes=[ptr], writer="user")
            assert snap.page_rev == prev_rev + 1
            prev_rev = snap.page_rev
            deltas.append(delta)

    # ScopeIsolation: view_b stayed untouched across every view_a transition.
    snap_b = store.get(scope_id, view_b)
    assert snap_b.data["selection"] == [999]
    assert snap_b.page_rev == 1

    # Delta monotonicity: applying deltas with duplicates/reordering using page_rev guard converges.
    applied_rev = 0
    seen_revs: list[int] = []
    for d in [*reversed(deltas), *deltas]:
        if d.page_rev > applied_rev:
            applied_rev = d.page_rev
            seen_revs.append(d.page_rev)
    assert applied_rev == prev_rev
    assert seen_revs == sorted(seen_revs)


def test_page_state_strict_size_depth_scalar_and_selection_bounds() -> None:
    store = PageStateStore()
    scope_id, view_id = "mod:bounds", "win-1"
    store.patch(scope_id, view_id, patch={"/selection": [1, 2]}, writer="user")
    baseline = store.get(scope_id, view_id)

    # Scalar > MAX_PAGE_STATE_SCALAR_CHARS rejected atomically.
    with pytest.raises(ValueError):
        store.patch(scope_id, view_id, patch={"/filters/q": "x" * (MAX_PAGE_STATE_SCALAR_CHARS + 1)}, writer="user")
    assert store.get(scope_id, view_id).page_rev == baseline.page_rev

    # Selection > MAX_SELECTION_IDS rejected atomically.
    with pytest.raises(ValueError):
        store.patch(scope_id, view_id, patch={"/selection": list(range(MAX_SELECTION_IDS + 1))}, writer="user")
    assert store.get(scope_id, view_id).page_rev == baseline.page_rev

    # Nesting deeper than MAX_PAGE_STATE_DEPTH rejected atomically.
    nested: Any = "leaf"
    for _ in range(MAX_PAGE_STATE_DEPTH + 2):
        nested = {"a": nested}
    with pytest.raises(ValueError):
        store.patch(scope_id, view_id, patch={"/filters/deep": nested}, writer="user")
    assert store.get(scope_id, view_id).page_rev == baseline.page_rev

    # Total payload > MAX_PAGE_STATE_BYTES rejected atomically.
    big = {f"/filters/k{i}": "a" * 200 for i in range((MAX_PAGE_STATE_BYTES // 200) + 5)}
    with pytest.raises(ValueError):
        store.patch(scope_id, view_id, patch=big, writer="user")
    assert store.get(scope_id, view_id).page_rev == baseline.page_rev


@settings(max_examples=80, deadline=None)
@given(
    mode=st.sampled_from(["observe", "assist"]),
    ceiling=st.sampled_from(["observe", "assist"]),
    read_only=st.booleans(),
    destructive=st.booleans(),
    rules=st.lists(
        st.builds(
            lambda tp, act, spec: ToolPolicyRule(tool_pattern=tp, action=act, speculate=spec),
            tp=st.sampled_from(["*", "netbox:*", "kestra:*", "kestra:trigger_flow_execution", "other:*"]),
            act=st.sampled_from(["allow", "confirm", "deny"]),
            spec=st.sampled_from([None, True, False]),
        ),
        max_size=5,
    ),
    server=st.sampled_from(["netbox", "kestra"]),
    raw_tool=st.sampled_from(["list_devices", "trigger_flow_execution", "apply_device_status_change"]),
)
def test_autonomy_policy_invariants(
    mode: Any,
    ceiling: Any,
    read_only: bool,
    destructive: bool,
    rules: list[ToolPolicyRule],
    server: str,
    raw_tool: str,
) -> None:
    policy = ToolPolicy(rules=rules)
    ctrl = AutonomyPolicyController(mode=mode, ceiling=ceiling, policy=policy)
    if ceiling == "observe":
        assert ctrl.mode == "observe"
        with pytest.raises(PermissionError):
            ctrl.set_mode("assist")
    exposed = f"{server}_{raw_tool}"
    decision = ctrl.evaluate_call(
        server_name=server,
        raw_tool_name=raw_tool,
        exposed_name=exposed,
        args={},
        read_only=read_only,
        destructive=destructive,
    )
    visible = ctrl.is_tool_visible_to_agent(
        server_name=server,
        raw_tool_name=raw_tool,
        exposed_name=exposed,
        read_only=read_only,
        destructive=destructive,
    )
    is_mutating = (not read_only) or destructive

    # ObserveNeverMutates: observe mode (or observe ceiling) NEVER allows or exposes mutating/destructive tools.
    if ctrl.mode == "observe" and is_mutating:
        assert decision.action == "deny"
        assert visible is False

    # Any matching rule with `speculate=False` disables speculation regardless of ordering.
    has_no_spec = any(
        r.speculate is False
        and not ToolPolicy(rules=[r]).allows_speculation(
            server_name=server, raw_tool_name=raw_tool, exposed_name=exposed,
        )
        for r in rules
    )
    assert ctrl.allows_speculation(
        server_name=server, raw_tool_name=raw_tool, exposed_name=exposed,
    ) is (not has_no_spec)

    # Destructive tools can NEVER silently execute as "allow".
    if destructive:
        assert decision.action in ("confirm", "deny")

    # Explicit deny ALWAYS wins over any allow/confirm rule regardless of ordering.
    has_matching_deny = any(
        r.action == "deny"
        and ToolPolicy(rules=[r]).evaluate(
            server_name=server,
            raw_tool_name=raw_tool,
            exposed_name=exposed,
            args={},
            read_only=True,
            destructive=False,
            autonomy_mode="assist",
        ).action
        == "deny"
        for r in rules
    )
    if has_matching_deny:
        assert decision.action == "deny"
        assert visible is False


@settings(max_examples=30, deadline=None)
@given(
    events=st.lists(
        st.sampled_from(["focus", "blur", "match_event", "other_event", "unmount", "remount"]),
        min_size=1,
        max_size=25,
    )
)
def test_subscription_coalescer_visibility_boundedness_and_zero_orphans(events: list[str]) -> None:
    async def _run() -> None:
        visible = {"main": False}
        running = 0
        max_concurrent = 0
        run_count = 0

        async def run_binding(_scope: str, _iid: str, _act: str) -> None:
            nonlocal running, max_concurrent, run_count
            running += 1
            max_concurrent = max(max_concurrent, running)
            run_count += 1
            await asyncio.sleep(0)
            running -= 1

        coalescer = SubscriptionCoalescer(
            is_page_visible=lambda _sid, pid: visible.get(pid, False),
            run_recipe=lambda _s, _r: asyncio.sleep(0),
            run_binding=run_binding,
            is_open=lambda: True,
            debounce_s=0.0,
            max_wait_s=0.0,
            min_binding_interval_s=0.0,
            max_scope_starts_per_sec=100,
        )

        def make_state(mounted: bool) -> ThreadSurfaceState:
            st_obj = ThreadSurfaceState(thread_id="mod:subtest")
            if mounted:
                st_obj, _, _, _ = st_obj.render_surface(
                    surface_id="grid",
                    target="canvas",
                    owner_kind="module",
                    actor="system",
                    components=[{"id": "root", "component": "Text", "text": "Grid"}],
                    data_model={},
                    tool_bindings={
                        "load": ToolBinding(
                            tool="netbox:list_devices",
                            on_load=True,
                            subscribe_on=[EventSubscriptionSpec(server="netbox", event="changelog", match={"object": "device"})],
                        )
                    },
                )
            return st_obj

        mounted = True
        coalescer.sync_scope("mod:subtest", make_state(True))
        assert coalescer.refcount() == 1

        for step in events:
            if step == "focus":
                visible["main"] = True
                coalescer.on_page_focus("mod:subtest", "main")
                await coalescer.flush_pending()
                assert ("mod:subtest", "main") not in coalescer.dirty_pages()
            elif step == "blur":
                visible["main"] = False
            elif step == "match_event":
                before = run_count
                matched = coalescer.on_event("netbox", "changelog", {"object": "device"})
                if not mounted:
                    assert matched == 0
                elif not visible["main"]:
                    assert ("mod:subtest", "main") in coalescer.dirty_pages()
                    await coalescer.flush_pending()
                    assert run_count == before
                else:
                    await coalescer.flush_pending()
                    assert run_count >= before + 1
            elif step == "other_event":
                before = run_count
                assert coalescer.on_event("netbox", "changelog", {"object": "site"}) == 0
                await coalescer.flush_pending()
                assert run_count == before
            elif step == "unmount":
                mounted = False
                coalescer.sync_scope("mod:subtest", make_state(False))
                assert coalescer.refcount() == 0
                assert coalescer.dirty_pages() == set()
            elif step == "remount":
                mounted = True
                coalescer.sync_scope("mod:subtest", make_state(True))
                assert coalescer.refcount() == 1

        assert max_concurrent <= 1
        await coalescer.aclose()
        assert coalescer.refcount() == 0
        assert coalescer.dirty_pages() == set()

    asyncio.run(_run())


def test_thread_surface_state_v1_backward_compat_roundtrip() -> None:
    legacy_v1_json = {
        "schema_version": 1,
        "thread_id": "t-legacy",
        "canvas_rev": 2,
        "layout": {"order": ["sf_1"], "layout_rev": 1, "user_arranged": False},
        "surfaces": {
            "sf_1": {
                "instance_id": "sf_1",
                "surface_id": "notes",
                "owner_kind": "model",
                "placement": "canvas",
                "content_rev": 1,
                "size": "normal",
                "payload": {
                    "kind": "a2ui",
                    "components": [{"id": "root", "component": "Text", "text": "Legacy"}],
                    "data_model": {"k": "v"},
                    "tool_bindings": {
                        "save": {"tool": "notes:save", "input_map": {"k": "/k"}},
                    },
                },
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
            }
        },
    }
    restored = ThreadSurfaceState.model_validate(legacy_v1_json)
    rec = restored.get_active("sf_1")
    assert rec is not None and isinstance(rec.payload, A2UIPayload)
    assert rec.owner_kind == "model"
    assert rec.payload.tool_bindings["save"].preview_tool is None
    assert rec.payload.tool_bindings["save"].on_change == []
    assert rec.payload.tool_bindings["save"].subscribe_on == []

    # Round-trip preserves schema_version=1 cleanly.
    dumped = restored.model_dump(mode="json")
    reloaded = ThreadSurfaceState.model_validate(dumped)
    assert reloaded.schema_version == 1
    assert reloaded.thread_id == "t-legacy"
