"""Canonical A2UI v1.0 validation: catalog checks, topology budgets, and op introspection.

Validates model- and extension-authored payloads against the official `a2ui-core`
Basic Catalog (plus Ara's extended catalog), rejects non-canonical v0.9 / snake_case
keys, enforces node/depth budgets, and scopes or inspects component IDs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from functools import lru_cache
from typing import TYPE_CHECKING, Any

lazy from a2ui.core.basic_catalog.v1_0 import BasicCatalog
lazy from a2ui.utils.renderer_state import validate_payload

from ara.core.a2ui_catalog import get_supported_catalogs
from ara.core.protocol import MAX_SURFACE_DEPTH, MAX_SURFACE_NODES

if TYPE_CHECKING:
    from a2ui.core.basic_catalog.v1_0 import BasicCatalog as _BasicCatalog


_DANGEROUS_IDS: frozenset[str] = frozenset({"__proto__", "constructor", "prototype"})

# Non-canonical v0.9 or Python snake_case keys that Pydantic's `populate_by_name`
# would otherwise accept on raw dict inputs and pass through verbatim to Web clients.
_NON_CANONICAL_COMPONENT_KEYS: frozenset[str] = frozenset(
    {
        "checks",
        "catalog_id",
        "poster_url",
        "enable_date",
        "enable_time",
        "display_style",
        "user_message",
        "function_call",
        "component_id",
        "surface_id",
        "data_model",
        "send_data_model",
    }
)

_LEGACY_V09_DIRECTIVE_KEYS: frozenset[str] = frozenset(
    {"call", "literalString", "literalNumber", "literalBoolean"}
)


@lru_cache(maxsize=1)
def get_basic_catalog() -> _BasicCatalog:
    """Return the singleton official A2UI v1.0 Basic Catalog."""
    return BasicCatalog()


def _assert_canonical_value(val: Any, *, path: str) -> None:
    """Reject non-canonical v0.9 bindings or snake_case aliases on raw dict payloads."""
    if isinstance(val, list):
        for idx, item in enumerate(val):
            _assert_canonical_value(item, path=f"{path}[{idx}]")
        return
    if not isinstance(val, Mapping):
        return

    keys = set(val.keys())
    # Reject v0.9 `{"path": "..."}` bindings (allow repeat template `{componentId, path}`).
    if keys == {"path"}:
        raise ValueError(
            f"Non-canonical v0.9 binding at {path}: use {{'@path': ...}} in A2UI v1.0."
        )
    bad_v09 = keys & _LEGACY_V09_DIRECTIVE_KEYS
    if bad_v09:
        k = sorted(bad_v09)[0]
        raise ValueError(
            f"Non-canonical v0.9 directive {k!r} at {path}: use A2UI v1.0 '@path'/'@call' syntax."
        )
    bad_snake = keys & _NON_CANONICAL_COMPONENT_KEYS
    if bad_snake:
        k = sorted(bad_snake)[0]
        raise ValueError(
            f"Non-canonical key {k!r} at {path}: use A2UI v1.0 camelCase / '@'-prefixed wire keys."
        )
    for k, v in val.items():
        if k == "context" or (k == "args" and "@call" in keys):
            # User action context maps and `@call` function argument maps may use
            # arbitrary parameter names (e.g. `toggleData` takes `args: {"path": ...}`),
            # while nested values must still use canonical `@path`/`@call`.
            if isinstance(v, Mapping):
                for ck, cv in v.items():
                    _assert_canonical_value(cv, path=f"{path}.{k}.{ck}")
            continue
        _assert_canonical_value(v, path=f"{path}.{k}")


def _assert_canonical_components(components: Sequence[Mapping[str, Any]]) -> None:
    for idx, comp in enumerate(components):
        cid = comp.get("id")
        if not isinstance(cid, str) or not cid.strip():
            raise ValueError(f"Component at index {idx} must have a non-empty string 'id'.")
        if cid in _DANGEROUS_IDS:
            raise ValueError(f"Disallowed component id {cid!r}.")
        _assert_canonical_value(comp, path=f"components[{cid}]")


def _resolve_pointer_for_budget(data_model: Mapping[str, Any], pointer: str, base_path: str = "") -> Any:
    raw = pointer.strip()
    if not raw or raw == "/":
        return data_model
    full = raw if raw.startswith("/") else f"{base_path.rstrip('/')}/{raw}"
    cur: Any = data_model
    for seg in full.lstrip("/").split("/"):
        seg = seg.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, Mapping) and seg in cur:
            cur = cur[seg]
        elif isinstance(cur, list) and seg.isdigit():
            i = int(seg)
            if 0 <= i < len(cur):
                cur = cur[i]
            else:
                return None
        else:
            return None
    return cur


def validate_surface_topology(
    components: Sequence[Mapping[str, Any]],
    data_model: Mapping[str, Any] | None = None,
    *,
    max_nodes: int = MAX_SURFACE_NODES,
    max_depth: int = MAX_SURFACE_DEPTH,
) -> None:
    """Enforce acyclicity, max depth, and expanded-node budget across the rendered tree.

    Blocks exponential DAG fan-out (e.g. a 15-component surface expanding to 10^10 nodes)
    and cycles introduced via `updateComponents` before any event reaches clients.
    """
    by_id: dict[str, Mapping[str, Any]] = {}
    for comp in components:
        cid = comp.get("id")
        if isinstance(cid, str) and cid:
            by_id[cid] = comp

    if "root" not in by_id:
        return

    dm = data_model or {}
    expanded = 0

    def _walk(cid: str, base_path: str, ancestors: frozenset[str], depth: int) -> None:
        nonlocal expanded
        if cid in ancestors:
            raise ValueError(f"Component cycle detected at {cid!r}.")
        if depth > max_depth:
            raise ValueError(f"Surface exceeds maximum nesting depth ({max_depth}).")
        comp = by_id.get(cid)
        if comp is None:
            return
        expanded += 1
        if expanded > max_nodes:
            raise ValueError(f"Surface exceeds maximum expanded node budget ({max_nodes}).")

        next_anc = ancestors | {cid}
        child = comp.get("child")
        if isinstance(child, str) and child:
            _walk(child, base_path, next_anc, depth + 1)

        children = comp.get("children")
        if isinstance(children, list):
            for ch in children:
                if isinstance(ch, str) and ch:
                    _walk(ch, base_path, next_anc, depth + 1)
        elif isinstance(children, Mapping):
            tpl_id = children.get("componentId")
            tpl_path = children.get("path")
            if isinstance(tpl_id, str) and isinstance(tpl_path, str):
                coll = _resolve_pointer_for_budget(dm, tpl_path, base_path)
                full_tpl_path = tpl_path if tpl_path.startswith("/") else f"{base_path.rstrip('/')}/{tpl_path}"
                if isinstance(coll, list):
                    for idx in range(len(coll)):
                        _walk(tpl_id, f"{full_tpl_path.rstrip('/')}/{idx}", next_anc, depth + 1)
                elif isinstance(coll, Mapping):
                    for key in coll:
                        _walk(tpl_id, f"{full_tpl_path.rstrip('/')}/{key}", next_anc, depth + 1)

        tabs = comp.get("tabs")
        if isinstance(tabs, list):
            for tab in tabs:
                if isinstance(tab, Mapping) and isinstance(tab.get("child"), str):
                    _walk(tab["child"], base_path, next_anc, depth + 1)

        for slot in ("trigger", "content", "fallback"):
            slot_id = comp.get(slot)
            if isinstance(slot_id, str) and slot_id:
                _walk(slot_id, base_path, next_anc, depth + 1)

    _walk("root", "", frozenset(), 0)


def scope_component_ids(
    components: Sequence[Mapping[str, Any]],
    *,
    prefix: str,
    partial: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Prefix non-`root` component IDs for generation-scoped button provenance.

    Returns `(rewritten_components, button_actions)` where `button_actions` maps
    each rendered `Button`'s scoped `id` -> `action.event.name`.
    """
    id_map: dict[str, str] = {}
    for comp in components:
        cid = comp.get("id")
        if isinstance(cid, str) and cid:
            id_map[cid] = "root" if cid == "root" else f"{prefix}{cid}"

    def _map_id(val: Any) -> Any:
        if isinstance(val, str) and val != "root":
            if partial:
                return val if val.startswith(prefix) else prefix + val
            return id_map.get(val, val)
        return val

    rewritten: list[dict[str, Any]] = []
    button_actions: dict[str, str] = {}
    for comp in components:
        copied = deepcopy(dict(comp))
        new_id = _map_id(copied.get("id"))
        copied["id"] = new_id
        if isinstance(copied.get("child"), str):
            copied["child"] = _map_id(copied["child"])
        children = copied.get("children")
        if isinstance(children, list):
            copied["children"] = [_map_id(c) for c in children]
        elif isinstance(children, dict) and isinstance(children.get("componentId"), str):
            children["componentId"] = _map_id(children["componentId"])
        if isinstance(copied.get("tabs"), list):
            for tab in copied["tabs"]:
                if isinstance(tab, dict) and isinstance(tab.get("child"), str):
                    tab["child"] = _map_id(tab["child"])
        for slot in ("trigger", "content", "fallback"):
            if isinstance(copied.get(slot), str):
                copied[slot] = _map_id(copied[slot])

        if copied.get("component") in ("Button", "ActionForm"):
            act = copied.get("action")
            if isinstance(act, Mapping):
                ev = act.get("event")
                if isinstance(ev, Mapping) and isinstance(ev.get("name"), str):
                    button_actions[str(new_id)] = ev["name"]

        rewritten.append(copied)

    return rewritten, button_actions


def extract_button_actions(components: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Return `{component_id: action_event_name}` for all `Button` and `ActionForm` controls in `components`."""
    out: dict[str, str] = {}
    for comp in components:
        if comp.get("component") in ("Button", "ActionForm") and isinstance(comp.get("id"), str):
            act = comp.get("action")
            if isinstance(act, Mapping):
                ev = act.get("event")
                if isinstance(ev, Mapping) and isinstance(ev.get("name"), str):
                    out[comp["id"]] = ev["name"]
    return out


def validate_a2ui_messages(
    messages: Sequence[dict[str, Any]],
    *,
    surface_catalog_ids: Mapping[str, str] | None = None,
) -> None:
    """Validate one or more A2UI v1.0 messages against the Basic and Ara Extended catalogs."""
    validate_payload(
        get_supported_catalogs(),
        list(messages),
        surface_catalog_ids=surface_catalog_ids,
    )


def _first_text_summary(components: Any) -> str | None:
    if not isinstance(components, list):
        return None
    for component in components:
        if not isinstance(component, Mapping) or component.get("component") != "Text":
            continue
        text = component.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        first_line = text.strip().splitlines()[0].lstrip("# ").strip()
        if first_line:
            return first_line[:80]
    return None


def extract_surface_summary(operations: Sequence[Mapping[str, Any]]) -> str | None:
    """Return a concise human-readable label for a batch of A2UI v1.0 operations."""
    for op in operations:
        if not isinstance(op, Mapping):
            continue
        for key in ("createSurface", "updateComponents"):
            body = op.get(key)
            if not isinstance(body, Mapping):
                continue
            summary = _first_text_summary(body.get("components"))
            if summary:
                return summary
            sid = body.get("surfaceId")
            if isinstance(sid, str) and sid:
                return sid
        body = op.get("deleteSurface")
        if isinstance(body, Mapping) and isinstance(body.get("surfaceId"), str):
            return f"Deleted surface {body['surfaceId']}"
    return None
