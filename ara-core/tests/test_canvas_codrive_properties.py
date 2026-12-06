"""Property checks for Canvas paths, confirmation scope, trust, and presence."""

from __future__ import annotations

import copy
from collections import OrderedDict
from dataclasses import replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from ara.core.canvas import A2UIPayload, ThreadSurfaceState
from ara.core.canvas.binding_spec import ToolBinding
from ara.core.canvas.pointers import (
    apply_pointer_patch, delete_json_pointer, get_json_pointer, set_json_pointer, validate_json_pointer,
)
from ara.core.canvas_presence import CanvasPresenceStore
from ara.core.codrive.args import resolve_binding_args
from ara.core.codrive.policy import (
    ConfirmationScope,
    ConfirmationStore,
    ResolvedMCPToolInfo,
    allows_automatic_binding,
    canonical_args_json,
    should_require_confirmation,
)

_JSON_SCALAR = st.none() | st.booleans() | st.integers() | st.text(max_size=20)


@settings(max_examples=100, derandomize=True)
@given(st.lists(_JSON_SCALAR, min_size=1, max_size=12), _JSON_SCALAR, st.data())
def test_array_pointer_assignment_delete_and_copy(elements, value, data) -> None:
    index = data.draw(st.integers(0, len(elements) - 1))
    document = {"a/b": {"~rows": [{"value": element} for element in elements]}, "sibling": 7}
    original = copy.deepcopy(document)
    path = f"/a~1b/~0rows/{index}"
    updated = set_json_pointer(document, f"{path}/value", value)
    assert get_json_pointer(updated, f"{path}/value", object()) == value
    expected = copy.deepcopy(document)
    expected["a/b"]["~rows"][index]["value"] = value
    assert updated == expected
    expected["a/b"]["~rows"].pop(index)
    assert delete_json_pointer(updated, path) == expected
    assert apply_pointer_patch(document, {f"{path}/value": None}, (path,)) == expected
    assert document == original
    with pytest.raises(ValueError):
        set_json_pointer(document, f"/a~1b/~0rows/{len(elements)}", value)
    with pytest.raises(ValueError):
        delete_json_pointer(document, "/a~1b/~0rows/٠")
    with pytest.raises(ValueError):
        set_json_pointer(document, "/a~1b/~0rows/00", value)


@settings(max_examples=40, derandomize=True)
@given(st.text(alphabet=" ab", max_size=10), _JSON_SCALAR)
def test_pointer_preserves_empty_keys_and_whitespace(key, value) -> None:
    path = f"/{key}"
    assert validate_json_pointer(path) == path
    binding = ToolBinding(tool="svc:run", input_map={"value": path}, omit_empty_args=False)
    patched = set_json_pointer({"sibling": 1}, path, value)
    assert patched == {"sibling": 1, key: value}
    assert resolve_binding_args(binding, event_context=None, data_model=patched) == {"value": value}
    assert delete_json_pointer(patched, path) == {"sibling": 1}
    for invalid in ("", " /field"):
        with pytest.raises(ValueError):
            validate_json_pointer(invalid)


@settings(max_examples=100, derandomize=True)
@given(_JSON_SCALAR, _JSON_SCALAR, _JSON_SCALAR, st.booleans())
def test_static_arguments_cannot_be_overridden_by_context_or_mapped_input(
    static_value, context_value, input_value, omit_empty,
) -> None:
    binding = ToolBinding(
        tool="svc:run", input_map={"fixed": "/field"}, static_args={"fixed": static_value},
        omit_empty_args=omit_empty,
    )
    args = resolve_binding_args(binding, event_context={"fixed": context_value}, data_model={"field": input_value})
    assert canonical_args_json(args) == canonical_args_json({"fixed": static_value})


@settings(max_examples=100, derandomize=True)
@given(st.booleans(), st.booleans(), st.booleans(), st.none() | st.booleans())
def test_confirmation_and_automatic_admission_respect_destruction_and_trust(
    trusted, read_only, destructive, confirm,
) -> None:
    binding = ToolBinding(tool="svc:run", confirm=confirm)
    tool = ResolvedMCPToolInfo("svc", "run", "run", read_only=read_only, destructive=destructive)
    requires, _ = should_require_confirmation(binding, tool_info=tool, trusted_template=trusted)
    assert requires == (destructive or confirm is True or (not read_only and not trusted))
    assert allows_automatic_binding(binding, tool) == (read_only and not destructive and confirm is not True)


@settings(max_examples=50, derandomize=True, deadline=None)
@given(st.lists(st.sampled_from(["input", "context", "code", "component", "binding", "sibling"]), min_size=1, max_size=8))
def test_model_edits_to_security_relevant_tile_fields_revoke_trust_monotonically(edits) -> None:
    state, _, rec, _ = ThreadSurfaceState(thread_id="thread").render_surface(
        surface_id="tile", target="canvas", owner_kind="model", actor="user", trusted_template=True,
        components=[
            {"id": "label", "component": "Text", "text": "ready"},
            {"id": "root", "component": "Button", "child": "label", "action": {"event": {
                "name": "run", "context": {"arg": {"@call": "formatString", "args": {
                    "value": {"@path": "/form/context"},
                }}},
            }}},
        ],
        data_model={"form": {"bound": "initial", "other": "initial", "context": "initial"}},
        tool_bindings={"run": {"tool": "svc:run", "input_map": {"arg": "/form/bound"}}},
    )
    trusted = True
    for index, edit in enumerate(edits):
        kwargs = {
            "input": {"data_model_path": "/form/bound", "data_model_value": f"value-{index}"},
            "context": {"data_model": {"form": {
                **rec.payload.data_model["form"], "context": f"value-{index}",
            }}},
            "sibling": {"data_model_path": "/form/other", "data_model_value": f"value-{index}"},
            "code": {"handler_code": f"def handle_action(action, state, context):\n    return {{'message': '{index}'}}\n"},
            "component": {"components": [{"id": "label", "component": "Text", "text": f"label-{index}"}]},
            "binding": {"tool_bindings": {"run": {"tool": "svc:run", "input_map": {"arg": "/form/bound"}}}},
        }[edit]
        state, _, rec = state.update_surface(surface_ref=rec.instance_id, actor="model", **kwargs)
        trusted = trusted and edit == "sibling"
        assert isinstance(rec.payload, A2UIPayload)
        assert rec.payload.trusted_template is trusted


_SCOPE = ConfirmationScope("runtime", "thread", "tile", "button", "run", "service", "tool", (1, 1, "digest"), 3, (True, False))
_SCOPE_CHANGES = [
    {"runtime_id": "other"}, {"thread_id": "other"}, {"instance_id": "other"},
    {"source_component_id": "other"}, {"action_name": "other"}, {"canonical_server": "other"},
    {"canonical_tool": "other"}, {"tool_generation": (1, 2, "digest")},
    {"content_rev": 4}, {"trust_state": (False, False)},
]


@settings(max_examples=100, derandomize=True)
@given(_JSON_SCALAR, st.sampled_from(_SCOPE_CHANGES), st.integers(0, 240), st.integers(1, 5))
def test_confirmation_store_scope_expiry_capacity_and_consumption(value, change, age, capacity) -> None:
    now = 0
    store = ConfirmationStore(clock=lambda: now, ttl=120, capacity=capacity)
    args = canonical_args_json({"value": value})
    tokens = [store.issue(_SCOPE, args)[0] for _ in range(capacity + 1)]
    assert len(set(tokens)) == len(tokens)
    assert store.consume(tokens[0], _SCOPE, args) is None
    current = tokens[-1]
    assert store.consume(current, replace(_SCOPE, **change), args) is None
    assert store.consume(current, _SCOPE, canonical_args_json({"different": value})) is None
    now += age
    assert store.consume(current, _SCOPE, args) == ({"value": value} if age < 120 else None)
    assert store.consume(current, _SCOPE, args) is None


class _PresenceMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.now = 0
        self.store = CanvasPresenceStore(clock=lambda: self.now, ttl=5, event_ttl=12, max_threads=2, max_clients=2)
        self.events: dict[int, int] = {}
        self.peers: OrderedDict[int, OrderedDict[int, tuple[int, int]]] = OrderedDict()

    @rule(ticks=st.integers(0, 7))
    def expire(self, ticks: int) -> None:
        self.now += ticks
        for thread, clients in list(self.peers.items()):
            for client, (_, touched) in list(clients.items()):
                if touched + 5 <= self.now:
                    del clients[client]
            if thread in self.events and self.events[thread] + 12 <= self.now:
                self.events.pop(thread)
            if not clients and thread not in self.events:
                del self.peers[thread]

    @rule(thread=st.integers(0, 2), client=st.integers(0, 2), page=st.integers(0, 3))
    def report(self, thread: int, client: int, page: int) -> None:
        clients = self.peers.setdefault(thread, OrderedDict())
        if client in clients and clients[client][0] != page:
            self.events[thread] = self.now
        clients[client] = (page, self.now)
        clients.move_to_end(client)
        self.peers.move_to_end(thread)
        if len(clients) > 2:
            clients.popitem(last=False)
        if len(self.peers) > 2:
            evicted, _ = self.peers.popitem(last=False)
            self.events.pop(evicted, None)
        self.store.update_presence(str(thread), client_id=str(client), active_page_id=str(page))

    @rule(thread=st.integers(0, 2), client=st.integers(0, 2))
    def leave(self, thread: int, client: int) -> None:
        if clients := self.peers.get(thread):
            clients.pop(client, None)
            if not clients and thread not in self.events:
                del self.peers[thread]
        self.store.update_presence(str(thread), client_id=str(client), leaving=True)

    @invariant()
    def visible_peers_match_leases(self) -> None:
        for thread in range(3):
            peers = self.store.peers(str(thread))
            # The event ring can keep a thread in the LRU after its leases expire. It cannot revive a peer.
            assert {peer.client_id: peer.active_page_id for peer in peers} == {
                str(client): str(page) for client, (page, _) in self.peers.get(thread, {}).items()
            }
            events = self.store.list_events(str(thread))
            assert (events[-1].updated_at if events else None) == self.events.get(thread)


TestPresenceLeases = _PresenceMachine.TestCase
TestPresenceLeases.settings = settings(max_examples=50, stateful_step_count=35, derandomize=True)


def test_activity_outlives_focus_for_agent_context() -> None:
    now = 0.0
    store = CanvasPresenceStore(clock=lambda: now)
    store.update_presence("thread", active_page_id="main", focused_surface_id="tile")
    store.record_event("thread", "mcp_tool", "user ran a tool on tile")
    now = 45
    assert not store.peers("thread")
    now = 5 * 60
    assert "user ran a tool on tile" in store.format_presence_manifest("thread")
    now = 1800
    assert not store.list_events("thread")
