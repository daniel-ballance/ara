"""Official Google A2UI v1.0 protocol primitives for `ara-core` and status chips.

Zero UI-framework imports. Capabilities, tools, and extensions construct and
validate canonical A2UI v1.0 (`https://a2ui.org/specification/v1.0-a2ui/`)
messages backed by `a2ui-core` and `a2ui-agent-sdk` (Basic Catalog v1.0),
carried over AG-UI 1.0 `ActivitySnapshotEvent`s with
`activity_type="a2ui-surface"` and `content={"a2ui_operations": [...]}`.
"""

from __future__ import annotations

import contextvars
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal

lazy from a2ui.builder import v1_0 as _a2ui_builder
lazy from a2ui.builder.core.base_node import ComponentBuilderNode
lazy from a2ui.core.basic_catalog.v1_0 import BasicCatalog
lazy from a2ui.core.exceptions import A2uiError
lazy from a2ui.core.processing import MessageProcessor
lazy from a2ui.core.schema.v1_0 import (
    A2uiRendererAction,
    A2uiRendererActionMessage,
    CreateSurface,
    CreateSurfaceMessage,
    DeleteSurface,
    DeleteSurfaceMessage,
    UpdateComponents,
    UpdateComponentsMessage,
    UpdateDataModel,
    UpdateDataModelMessage,
)
lazy from a2ui.utils.renderer_state import validate_payload
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_ai import ToolReturn
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import CapabilityEvent, InstructionPart
from pydantic_ai.toolsets import FunctionToolset
from pydantic_core import to_jsonable_python

from ara.core.a2ui_catalog import (
    ARA_CATALOG_ID,
    EXTENDED_COMPONENT_NAMES,
    UIComponentDescribeResult,
    UIComponentSearchResult,
    describe_ui_components,
    get_ara_catalog,
    get_supported_catalogs,
    resolve_catalog_id,
    search_ui_components,
)

if TYPE_CHECKING:
    from a2ui.builder.core.base_node import ComponentBuilderNode as _ComponentBuilderNode
    from a2ui.core.basic_catalog.v1_0 import BasicCatalog as _BasicCatalog
    from a2ui.core.schema.v1_0 import A2uiRendererAction as _A2uiRendererAction

A2UI_PROTOCOL_VERSION: Literal["1.0"] = "1.0"
A2UI_ACTIVITY_TYPE = "a2ui-surface"
A2UI_OPERATIONS_KEY = "a2ui_operations"
BASIC_CATALOG_ID = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"

if TYPE_CHECKING:
    from ara.core.canvas import CanvasCommit, TileSize, TranscriptAnchor

STATUS_ACTIVITY_TYPE = "ara.status"
STATUS_MESSAGE_ID = "ara-status"

MAX_SURFACE_NODES = 1024
MAX_SURFACE_DEPTH = 32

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

StatusTone = Literal["muted", "info", "accent", "success", "warning", "error"]


@lru_cache(maxsize=1)
def get_basic_catalog() -> _BasicCatalog:
    """Return the singleton official A2UI v1.0 Basic Catalog."""
    return BasicCatalog()


class StatusChip(BaseModel):
    """Interface-agnostic status badge emitted by `ara-core` extensions over AG-UI."""

    id: str
    label: str
    tone: StatusTone = "muted"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class ActionEvent(BaseModel):
    """Canonical A2UI v1.0 renderer-to-agent `action` delivered to `@ext.action(...)`."""

    model_config = ConfigDict(populate_by_name=True)

    name: str
    surface_id: str = Field(alias="surfaceId")
    source_component_id: str = Field(default="root", alias="sourceComponentId")
    timestamp: str = Field(default_factory=_utc_now_iso)
    context: dict[str, Any] = Field(default_factory=dict)
    user_message: str | None = Field(default=None, alias="userMessage")
    thread_id: str | None = Field(default=None, alias="threadId")

    @property
    def local_id(self) -> str:
        return self.surface_id.split(":", 1)[1] if ":" in self.surface_id else self.surface_id

    @classmethod
    def from_renderer_action(
        cls,
        action: _A2uiRendererAction,
        *,
        thread_id: str | None = None,
    ) -> ActionEvent:
        return cls(
            name=action.name,
            surface_id=action.surface_id,
            source_component_id=action.source_component_id,
            timestamp=action.timestamp,
            context=dict(action.context or {}),
            user_message=action.user_message,
            thread_id=thread_id,
        )

    def to_renderer_message(self) -> dict[str, Any]:
        """Serialize as a canonical A2UI v1.0 `renderer_to_agent` action envelope."""
        msg = A2uiRendererActionMessage(
            action=A2uiRendererAction(
                name=self.name,
                surface_id=self.surface_id,
                source_component_id=self.source_component_id,
                timestamp=self.timestamp,
                context=dict(self.context),
                user_message=self.user_message,
            )
        )
        return msg.model_dump(mode="json", by_alias=True, exclude_none=True)


A2UIUserAction = ActionEvent


# ── Official A2UI v1.0 Basic Catalog Authoring Namespace ─────────────────────


class _UINamespaceMeta(type):
    """Lazily resolve official A2UI v1.0 Basic Catalog builders from `a2ui.builder.v1_0`."""

    _EXPORTS: frozenset[str] = frozenset(
        {
            "Text",
            "Image",
            "Icon",
            "IconNameSvgPath",
            "Video",
            "AudioPlayer",
            "Row",
            "Column",
            "List",
            "Card",
            "Tabs",
            "TabItem",
            "Modal",
            "Divider",
            "Button",
            "TextField",
            "CheckBox",
            "ChoicePicker",
            "ChoicePickerOption",
            "Slider",
            "DateTimeInput",
            "Action",
            "ActionEvent",
            "DataBinding",
            "DynamicChildList",
            "CheckRule",
            "FunctionCall",
            "AccessibilityAttributes",
            "flatten_component_tree",
            "Required",
            "Regex",
            "Length",
            "Numeric",
            "Email",
            "FormatString",
            "FormatNumber",
            "FormatCurrency",
            "FormatDate",
            "Pluralize",
            "OpenUrl",
            "And",
            "Or",
            "Not",
        }
    )

    def __getattr__(cls, name: str) -> Any:
        if name == "ComponentNode":
            return ComponentBuilderNode
        if name in cls._EXPORTS:
            val = getattr(_a2ui_builder, name)
            setattr(cls, name, val)
            return val
        raise AttributeError(f"type object 'ui' has no attribute {name!r}")

    def __dir__(cls) -> list[str]:
        return sorted(set(super().__dir__()) | cls._EXPORTS | {"ComponentNode"})


class ui(metaclass=_UINamespaceMeta):
    """Official A2UI v1.0 Basic Catalog Pydantic builders (`from ara.core import ui`)."""


def flatten_root(root: _ComponentBuilderNode) -> list[dict[str, Any]]:
    """Flatten a nested `a2ui.builder.v1_0` tree ensuring the root component has `id='root'`."""
    pinned = root if root.id == "root" else root.model_copy(update={"id": "root"})
    return _a2ui_builder.flatten_component_tree(pinned)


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
                    for key in coll.keys():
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


def _normalize_components(
    *,
    root: _ComponentBuilderNode | None = None,
    components: Sequence[dict[str, Any] | _ComponentBuilderNode] | None = None,
) -> list[dict[str, Any]] | None:
    if root is not None and components is not None:
        raise ValueError("Pass either `root` or `components`, not both.")
    if root is not None:
        return flatten_root(root)
    if components is None:
        return None
    out: list[dict[str, Any]] = []
    for item in components:
        if isinstance(item, ComponentBuilderNode):
            out.extend(_a2ui_builder.flatten_component_tree(item))
        elif isinstance(item, Mapping):
            out.append(deepcopy(dict(item)))
        else:
            raise TypeError(
                f"Expected A2UI v1.0 component dict or ComponentBuilderNode, got {type(item).__name__}"
            )
    _assert_canonical_components(out)
    return out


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

        if copied.get("component") == "Button":
            act = copied.get("action")
            if isinstance(act, Mapping):
                ev = act.get("event")
                if isinstance(ev, Mapping) and isinstance(ev.get("name"), str):
                    button_actions[str(new_id)] = ev["name"]

        rewritten.append(copied)

    return rewritten, button_actions


def extract_button_actions(components: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Return `{component_id: action_event_name}` for all `Button`s in `components`."""
    out: dict[str, str] = {}
    for comp in components:
        if comp.get("component") == "Button" and isinstance(comp.get("id"), str):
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


def build_create_surface(
    surface_id: str,
    *,
    root: _ComponentBuilderNode | None = None,
    components: Sequence[dict[str, Any] | _ComponentBuilderNode] | None = None,
    data_model: dict[str, Any] | None = None,
    send_data_model: bool = False,
    catalog_id: str = BASIC_CATALOG_ID,
    validate: bool = True,
) -> dict[str, Any]:
    """Construct and validate a canonical A2UI v1.0 `createSurface` message."""
    flat = _normalize_components(root=root, components=components)
    resolved_catalog_id = resolve_catalog_id(flat, requested=catalog_id)
    safe_dm = to_jsonable_python(data_model) if data_model is not None else None
    msg = CreateSurfaceMessage(
        create_surface=CreateSurface(
            surface_id=surface_id,
            catalog_id=resolved_catalog_id,
            components=flat,
            data_model=safe_dm,
            send_data_model=True if send_data_model else None,
        )
    )
    dumped = msg.model_dump(mode="json", by_alias=True, exclude_none=True)
    if validate:
        validate_a2ui_messages([dumped])
        if flat is not None:
            validate_surface_topology(flat, safe_dm if isinstance(safe_dm, Mapping) else None)
    return dumped


def build_update_components(
    surface_id: str,
    *,
    root: _ComponentBuilderNode | None = None,
    components: Sequence[dict[str, Any] | _ComponentBuilderNode] | None = None,
    catalog_id: str = BASIC_CATALOG_ID,
    validate: bool = True,
) -> dict[str, Any]:
    """Construct and validate a canonical A2UI v1.0 `updateComponents` message."""
    flat = _normalize_components(root=root, components=components)
    if not flat:
        raise ValueError("updateComponents requires at least one component.")
    msg = UpdateComponentsMessage(
        update_components=UpdateComponents(
            surface_id=surface_id,
            components=flat,
        )
    )
    dumped = msg.model_dump(mode="json", by_alias=True, exclude_none=True)
    if validate:
        validate_a2ui_messages([dumped], surface_catalog_ids={surface_id: catalog_id})
    return dumped


def build_update_data_model(
    surface_id: str,
    *,
    value: Any,
    path: str | None = None,
    catalog_id: str = BASIC_CATALOG_ID,
    validate: bool = True,
) -> dict[str, Any]:
    """Construct and validate a canonical A2UI v1.0 `updateDataModel` message.

    `value` is required (nullable). Passing `value=None` explicitly serializes
    `"value": null` to delete the key at `path`.
    """
    json_val = to_jsonable_python(value)
    msg = UpdateDataModelMessage(
        update_data_model=UpdateDataModel(
            surface_id=surface_id,
            path=path,
            value=json_val,
        )
    )
    dumped = msg.model_dump(mode="json", by_alias=True, exclude_unset=True)
    dumped["version"] = A2UI_PROTOCOL_VERSION
    inner = dumped["updateDataModel"]
    if path is None:
        inner.pop("path", None)
    inner["value"] = json_val
    if validate:
        validate_a2ui_messages([dumped], surface_catalog_ids={surface_id: catalog_id})
    return dumped


def build_delete_surface(
    surface_id: str,
    *,
    catalog_id: str = BASIC_CATALOG_ID,
    validate: bool = True,
) -> dict[str, Any]:
    """Construct and validate a canonical A2UI v1.0 `deleteSurface` message."""
    msg = DeleteSurfaceMessage(delete_surface=DeleteSurface(surface_id=surface_id))
    dumped = msg.model_dump(mode="json", by_alias=True, exclude_none=True)
    if validate:
        validate_a2ui_messages([dumped], surface_catalog_ids={surface_id: catalog_id})
    return dumped


# ── Per-Thread Canonical Surface State Store ─────────────────────────────────


@dataclass
class _LiveSurface:
    surface_id: str
    catalog_id: str
    components: dict[str, dict[str, Any]]
    data_model: dict[str, Any]
    send_data_model: bool = False

    def to_create_op(self) -> dict[str, Any]:
        return build_create_surface(
            self.surface_id,
            components=list(self.components.values()),
            data_model=deepcopy(self.data_model) if self.data_model else None,
            send_data_model=self.send_data_model,
            catalog_id=self.catalog_id,
            validate=False,
        )


class ThreadSurfaceStore:
    """Maintains validated, self-contained A2UI v1.0 surface state for one thread.

    Every mutation validates against the official `a2ui-core` `BasicCatalog` and
    `MessageProcessor` plus expanded-node/cycle budgets, and produces a
    self-contained `replace=True` AG-UI `a2ui-surface` operation batch so any
    conforming AG-UI client or reconnecting session restores the exact surface.
    """

    def __init__(self) -> None:
        self._surfaces: dict[str, _LiveSurface] = {}

    @classmethod
    def from_history(cls, messages: Sequence[Any]) -> ThreadSurfaceStore:
        """Restore the latest model-authored snapshots in a single pass over history."""
        from pydantic_ai.messages import ModelRequest, ToolReturnPart

        snapshots = {}
        for msg in messages:
            if not isinstance(msg, ModelRequest):
                continue
            for part in msg.parts:
                if not isinstance(part, ToolReturnPart):
                    continue
                if not isinstance(part.metadata, dict):
                    continue
                payload = part.metadata.get("ara_a2ui_snapshot")
                if isinstance(payload, dict):
                    for key in ("createSurface", "deleteSurface"):
                        body = payload.get(key)
                        if isinstance(body, dict):
                            sid = body.get("surfaceId")
                            if isinstance(sid, str) and sid.strip() and ":" not in sid:
                                if key == "deleteSurface":
                                    snapshots.pop(sid, None)
                                else:
                                    snapshots[sid] = body

        return cls.from_checkpoint([{"createSurface": body} for body in snapshots.values()])

    @classmethod
    def from_checkpoint(cls, operations: Sequence[dict[str, Any]]) -> ThreadSurfaceStore:
        store = cls()
        for op in operations:
            body = op.get("createSurface")
            if not isinstance(body, dict):
                continue
            sid = body.get("surfaceId")
            if not isinstance(sid, str) or not sid.strip() or ":" in sid:
                continue
            try:
                store.create(
                    sid, components=body.get("components"), data_model=body.get("dataModel"),
                    send_data_model=body.get("sendDataModel", False),
                    catalog_id=body.get("catalogId", BASIC_CATALOG_ID),
                )
            except (A2uiError, ValidationError, ValueError, TypeError):
                continue
        return store

    def model_checkpoint(self) -> list[dict[str, Any]]:
        return [surface.to_create_op() for sid, surface in self._surfaces.items() if ":" not in sid]

    def has(self, surface_id: str) -> bool:
        return surface_id in self._surfaces

    def get_button_actions(self, surface_id: str) -> dict[str, str]:
        surf = self._surfaces.get(surface_id)
        if surf is None:
            return {}
        return extract_button_actions(list(surf.components.values()))

    def create(
        self,
        surface_id: str,
        *,
        root: _ComponentBuilderNode | None = None,
        components: Sequence[dict[str, Any] | _ComponentBuilderNode] | None = None,
        data_model: dict[str, Any] | None = None,
        send_data_model: bool = False,
        catalog_id: str = BASIC_CATALOG_ID,
    ) -> list[dict[str, Any]]:
        op = build_create_surface(
            surface_id,
            root=root,
            components=components,
            data_model=data_model,
            send_data_model=send_data_model,
            catalog_id=catalog_id,
            validate=True,
        )
        cs = op["createSurface"]
        comp_map = {str(c["id"]): deepcopy(c) for c in cs.get("components", [])}
        dm = deepcopy(cs.get("dataModel") or {})
        self._surfaces[surface_id] = _LiveSurface(
            surface_id=surface_id,
            catalog_id=catalog_id,
            components=comp_map,
            data_model=dm,
            send_data_model=send_data_model,
        )
        return [op]

    def update_components(
        self,
        surface_id: str,
        *,
        root: _ComponentBuilderNode | None = None,
        components: Sequence[dict[str, Any] | _ComponentBuilderNode] | None = None,
    ) -> list[dict[str, Any]]:
        live = self._surfaces.get(surface_id)
        if live is None:
            raise ValueError(f"Surface {surface_id!r} does not exist; create it first.")
        op = build_update_components(
            surface_id,
            root=root,
            components=components,
            catalog_id=live.catalog_id,
            validate=True,
        )
        merged = dict(live.components)
        for comp in op["updateComponents"]["components"]:
            merged[str(comp["id"])] = deepcopy(comp)
        merged_list = list(merged.values())
        # Validate merged full tree for integrity, cycles, and expanded-node budget.
        full_op = build_create_surface(
            surface_id,
            components=merged_list,
            data_model=live.data_model if live.data_model else None,
            send_data_model=live.send_data_model,
            catalog_id=live.catalog_id,
            validate=True,
        )
        live.components = merged
        return [full_op]

    def update_data_model(
        self,
        surface_id: str,
        *,
        value: Any,
        path: str | None = None,
    ) -> list[dict[str, Any]]:
        live = self._surfaces.get(surface_id)
        if live is None:
            raise ValueError(f"Surface {surface_id!r} does not exist; create it first.")
        upd_op = build_update_data_model(
            surface_id,
            path=path,
            value=value,
            catalog_id=live.catalog_id,
            validate=True,
        )
        # Apply via official a2ui-core MessageProcessor so JSON Pointer & null-delete
        # semantics match the Google reference implementation identically.
        proc = MessageProcessor(catalogs=get_supported_catalogs())
        try:
            proc.process_messages([live.to_create_op(), upd_op])
            surf_model = proc.model.get_surface(surface_id)
            next_dm = deepcopy(surf_model.data_model.get("/")) if surf_model is not None else {}
            if not isinstance(next_dm, dict):
                next_dm = {}
        finally:
            proc.dispose()

        validate_surface_topology(list(live.components.values()), next_dm)
        live.data_model = next_dm
        return [live.to_create_op()]

    def delete(self, surface_id: str, *, require_exists: bool = False) -> list[dict[str, Any]]:
        if require_exists and surface_id not in self._surfaces:
            raise ValueError(f"Surface {surface_id!r} does not exist.")
        live = self._surfaces.pop(surface_id, None)
        catalog_id = live.catalog_id if live is not None else BASIC_CATALOG_ID
        return [build_delete_surface(surface_id, catalog_id=catalog_id, validate=True)]

    def snapshot_activity_messages(self) -> list[Any]:
        """Return canonical AG-UI `ActivityMessage`s for every live surface in this thread."""
        from ag_ui.core import ActivityMessage

        return [
            ActivityMessage(
                id=surf.surface_id,
                role="activity",
                activity_type=A2UI_ACTIVITY_TYPE,
                content={A2UI_OPERATIONS_KEY: [surf.to_create_op()]},
            )
            for surf in self._surfaces.values()
        ]


_ACTIVE_SURFACE_STORE_VAR: contextvars.ContextVar[ThreadSurfaceStore | None] = (
    contextvars.ContextVar("ara_active_surface_store", default=None)
)


def bind_active_surface_store(
    store: ThreadSurfaceStore | None,
) -> contextvars.Token[ThreadSurfaceStore | None]:
    return _ACTIVE_SURFACE_STORE_VAR.set(store)


def reset_active_surface_store(token: contextvars.Token[ThreadSurfaceStore | None]) -> None:
    _ACTIVE_SURFACE_STORE_VAR.reset(token)


@contextmanager
def active_surface_store(store: ThreadSurfaceStore | None) -> Iterator[None]:
    tok = _ACTIVE_SURFACE_STORE_VAR.set(store)
    try:
        yield
    finally:
        _ACTIVE_SURFACE_STORE_VAR.reset(tok)


def extract_surface_summary(operations: Sequence[Mapping[str, Any]]) -> str | None:
    """Return a concise human-readable label for a batch of A2UI v1.0 operations."""
    for op in operations:
        if not isinstance(op, Mapping):
            continue
        for key in ("createSurface", "updateComponents"):
            body = op.get(key)
            if isinstance(body, Mapping):
                comps = body.get("components")
                if isinstance(comps, list):
                    for comp in comps:
                        if isinstance(comp, Mapping) and comp.get("component") == "Text":
                            txt = comp.get("text")
                            if isinstance(txt, str) and txt.strip():
                                first_line = txt.strip().splitlines()[0].lstrip("# ").strip()
                                if first_line:
                                    return first_line[:80]
                sid = body.get("surfaceId")
                if isinstance(sid, str) and sid:
                    return sid
        body = op.get("deleteSurface")
        if isinstance(body, Mapping) and isinstance(body.get("surfaceId"), str):
            return f"Deleted surface {body['surfaceId']}"
    return None


_A2UI_DESIGN_AND_CATALOG_RULES = (
    "Layout & interactivity guidance:\n"
    "- The host already frames every surface in a titled card, so NEVER make `root` a `Card` "
    "(no frame inside a frame) and never nest a `Card` inside another `Card`. Start `root` with a "
    "`Column` (or `Row`/`Tabs`), use `Card` only for distinct sub-panels side by side inside a "
    "`Row` or `Column`/`List`, and use `Divider` or spacing between sections. Don't repeat the "
    "surface `title` as an identical top heading inside `root`.\n"
    "- Lead with the key takeaway or primary controls/results before supporting detail, and keep "
    "surrounding chat prose brief instead of repeating what the surface already shows.\n"
    "- Make interactivity real: initialize `data_model`, bind each input (`TextField`, `CheckBox`, "
    "`ChoicePicker`, `Slider`, `DateTimeInput`) to its own `@path`, keep editable values out of "
    "static titles, and ensure every `Button` label honestly matches its action (never promise "
    "saving or mutating if the button only sends a message back to you).\n"
    "A2UI v1.0 catalog & progressive discovery:\n"
    "- `surface_id` must NOT contain `:` (reserved for read-only core extension tiles).\n"
    "- `components` is a FLAT adjacency list of objects, each with unique identifier `id` "
    "(snake_case/alphanumeric — **NO hyphens `-`**; `surface_id` may use hyphens) and "
    "`component` (PascalCase name). One component MUST have `id: \"root\"`.\n"
    "- Parent containers reference children by string ID (`child: \"id\"`, `children: [\"id1\", ...]`, "
    "or dynamic template `children: {\"componentId\": \"tpl\", \"path\": \"/items\"}`).\n"
    "- Dynamic data bindings use `{\"@path\": \"/pointer\"}` (or relative path inside templates); "
    "functions use `{\"@call\": \"formatString\", \"args\": {\"value\": \"...\"}}`; "
    "validation checks use `@checks: [{\"condition\": ..., \"message\": \"...\"}]`.\n"
    "- Buttons require `child` (ID of a `Text`/`Row` label) and `action`. Pick the lightest action mode:\n"
    "  1) **Client state (0 ms, 0 tokens):** `{\"functionCall\": {\"@call\": \"setData\"|\"mergeData\"|\"toggleData\"|\"resetData\"|\"batch\"|\"openUrl\", \"args\": {...}}}` for resets, toggles, wizards, and local visibility.\n"
    "  2) **Sandboxed Python (`handler_code` on `render_surface`/`update_surface`, 0 `/trust`):** pass a pure-Python module defining `def handle_action(action, state, context):` — `state` automatically receives the live client `data_model` even when `context` is `{}` — for deterministic **code-only** (`return {\"data_model\": ..., \"message\": ...}`), **code+prompt** (`return {\"data_model\": ..., \"prompt\": ...}`), or fallthrough **prompt-only** (`return None`). Verify handlers with `test_surface_action(...)`.\n"
    "  3) **Prompt-only:** `{\"event\": {\"name\": \"...\", \"context\": {...}, \"userMessage\": \"...\"}}` with no handler when real agent reasoning or tool use is needed.\n"
    "- Core layout/content/input components: `Column`, `Row`, `List`, "
    "`Card` (for distinct sub-panels inside a Row/Column, never as `root` or nested), "
    "`Show` (conditional visibility: `when`, `child`, optional `fallback`), "
    "`Tabs`, `Modal`, `Divider`, `Text` (Markdown-capable), `Icon`, `Image`, `Video`, "
    "`AudioPlayer`, `Button`, `TextField`, `CheckBox`, `ChoicePicker`, `Slider`, `DateTimeInput`.\n"
    "- Extended visualization components (auto-validated via Ara's extended catalog): "
    "`data` (`Metric`, `SegmentedBar`, `Table`, `CodeBlock`), `charts` (`Chart`: bar/horizontalBar/"
    "stackedBar/line/area/pie/donut/scatter), `geo` (`GeoMap`: US states & world choropleth), "
    "`diagrams` (`Diagram`: Mermaid flowcharts/sequence/state/ER/gantt/timeline).\n"
    "- Progressive discovery: call `search_ui_components(query?, category?)` to find the best "
    "component(s) for a situation and `describe_ui_components(names=[...])` to fetch exact prop "
    "schemas and a JSON example before rendering any extended or unfamiliar component.\n"
    "- Standard functions (`@call`): `required`, `regex`, `length`, `numeric`, `email`, "
    "`formatString`, `formatNumber`, `formatCurrency`, `formatDate`, `pluralize`, `openUrl`, "
    "`and`, `or`, `not`, `eq`, `neq`, `setData`, `mergeData`, `toggleData`, `resetData`, `batch`."
)


def _build_a2ui_instructions() -> str:
    """Generate concise, spec-accurate A2UI v1.0 model instructions."""
    return (
        "You have official Google A2UI v1.0 + Ara Extended Visualization tools (`a2ui_create_surface`, "
        "`a2ui_update_components`, `a2ui_update_data_model`, `a2ui_delete_surface`, "
        "`search_ui_components`, `describe_ui_components`) "
        f"backed by Basic Catalog (`{BASIC_CATALOG_ID}`) and Ara Catalog (`{ARA_CATALOG_ID}`). "
        "Prefer A2UI surfaces over walls of text whenever visual structure, numbers, charts, maps, "
        "diagrams, or interactive controls make the answer clearer—without waiting for the user to "
        "name components.\n"
        "- `a2ui_update_data_model` requires explicit `value` (`null` deletes `path`).\n"
        f"{_A2UI_DESIGN_AND_CATALOG_RULES}"
    )


_A2UI_INSTRUCTIONS = _build_a2ui_instructions()


# ── AG-UI Capability Events & Model Capability ───────────────────────────────


@dataclass(kw_only=True)
class A2UIOperationsEvent(CapabilityEvent, namespace="ara_a2ui"):
    """Emit self-contained canonical A2UI v1.0 operations on the active AG-UI stream."""

    surface_id: str
    operations: list[dict[str, Any]] = field(default_factory=list)
    replace: bool = True

    def to_agui_event(self) -> Any:
        from ag_ui.core import ActivitySnapshotEvent

        return ActivitySnapshotEvent(
            message_id=self.surface_id,
            activity_type=A2UI_ACTIVITY_TYPE,
            content={A2UI_OPERATIONS_KEY: list(self.operations)},
            replace=self.replace,
        )


@dataclass(kw_only=True)
class StatusChipsEvent(CapabilityEvent, namespace="ara_a2ui"):
    """Publish interface-agnostic status chips onto the active AG-UI stream."""

    chips: tuple[StatusChip, ...] = ()

    def to_agui_event(self) -> Any:
        from ag_ui.core import ActivitySnapshotEvent

        return ActivitySnapshotEvent(
            message_id=STATUS_MESSAGE_ID,
            activity_type=STATUS_ACTIVITY_TYPE,
            content={"chips": [chip.model_dump(mode="json") for chip in self.chips]},
            replace=True,
        )


async def emit_create_surface(
    ctx: RunContext[Any],
    surface_id: str,
    *,
    root: _ComponentBuilderNode | None = None,
    components: Sequence[dict[str, Any] | _ComponentBuilderNode] | None = None,
    data_model: dict[str, Any] | None = None,
    send_data_model: bool = False,
) -> A2UIOperationsEvent:
    """Validate and emit a self-contained A2UI v1.0 `createSurface` operation."""
    store = _ACTIVE_SURFACE_STORE_VAR.get()
    if store is not None:
        ops = store.create(
            surface_id,
            root=root,
            components=components,
            data_model=data_model,
            send_data_model=send_data_model,
        )
    else:
        ops = [
            build_create_surface(
                surface_id,
                root=root,
                components=components,
                data_model=data_model,
                send_data_model=send_data_model,
            )
        ]
    event = A2UIOperationsEvent(surface_id=surface_id, operations=ops, replace=True)
    await ctx.emit(event)
    return event


async def emit_update_components(
    ctx: RunContext[Any],
    surface_id: str,
    *,
    root: _ComponentBuilderNode | None = None,
    components: Sequence[dict[str, Any] | _ComponentBuilderNode] | None = None,
) -> A2UIOperationsEvent:
    """Validate and emit updated A2UI v1.0 surface state (compacted self-contained snapshot)."""
    store = _ACTIVE_SURFACE_STORE_VAR.get()
    if store is not None:
        ops = store.update_components(surface_id, root=root, components=components)
    else:
        ops = [build_update_components(surface_id, root=root, components=components)]
    event = A2UIOperationsEvent(surface_id=surface_id, operations=ops, replace=True)
    await ctx.emit(event)
    return event


async def emit_update_data_model(
    ctx: RunContext[Any],
    surface_id: str,
    *,
    value: Any,
    path: str | None = None,
) -> A2UIOperationsEvent:
    """Validate and emit updated A2UI v1.0 data model (compacted self-contained snapshot)."""
    store = _ACTIVE_SURFACE_STORE_VAR.get()
    if store is not None:
        ops = store.update_data_model(surface_id, path=path, value=value)
    else:
        ops = [build_update_data_model(surface_id, path=path, value=value)]
    event = A2UIOperationsEvent(surface_id=surface_id, operations=ops, replace=True)
    await ctx.emit(event)
    return event


async def emit_delete_surface(
    ctx: RunContext[Any],
    surface_id: str,
) -> A2UIOperationsEvent:
    """Validate and emit an A2UI v1.0 `deleteSurface` operation."""
    store = _ACTIVE_SURFACE_STORE_VAR.get()
    if store is not None:
        ops = store.delete(surface_id, require_exists=True)
    else:
        ops = [build_delete_surface(surface_id)]
    event = A2UIOperationsEvent(surface_id=surface_id, operations=ops, replace=True)
    await ctx.emit(event)
    return event


async def emit_status_chips(
    ctx: RunContext[Any],
    chips: Sequence[StatusChip],
) -> StatusChipsEvent:
    """Emit updated `StatusChip`s onto the AG-UI stream from inside a tool."""
    event = StatusChipsEvent(chips=tuple(chips))
    await ctx.emit(event)
    return event


def _validate_model_surface_id(surface_id: str) -> None:
    if not surface_id.strip():
        raise ModelRetry("Invalid surface_id: surface_id must be a non-empty string.")
    if ":" in surface_id:
        raise ModelRetry(
            f"Invalid surface_id {surface_id!r}: model-authored surfaces cannot contain `:` "
            "(the `<extension>:<id>` namespace is reserved for core extensions)."
        )


def _format_validation_error(exc: Exception) -> str:
    return f"Invalid A2UI v1.0 payload ({type(exc).__name__}): {exc}"


@dataclass
class A2UICapability(AbstractCapability[Any]):
    """Pydantic AI capability exposing official A2UI v1.0 surface lifecycle tools."""

    id: str = "ara_a2ui"
    include_instructions: bool = True
    _toolset: FunctionToolset[Any] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        toolset: FunctionToolset[Any] = FunctionToolset(id=self.id)

        @toolset.tool
        async def a2ui_create_surface(
            ctx: RunContext[Any],
            surface_id: str,
            components: list[dict[str, Any]],
            data_model: dict[str, Any] | None = None,
        ) -> ToolReturn:
            """Create (or replace) a live A2UI v1.0 surface using Basic Catalog components. Start `root` with a `Column` (not `Card`; the host already frames the surface)."""
            _validate_model_surface_id(surface_id)
            try:
                event = await emit_create_surface(
                    ctx,
                    surface_id,
                    components=components,
                    data_model=data_model,
                )
            except (A2uiError, ValidationError, ValueError, TypeError) as exc:
                raise ModelRetry(_format_validation_error(exc)) from exc
            return ToolReturn(
                f"Created A2UI v1.0 surface {surface_id!r} ({len(components)} components).",
                metadata={"ara_a2ui_snapshot": event.operations[0]},
            )

        @toolset.tool
        async def a2ui_update_components(
            ctx: RunContext[Any],
            surface_id: str,
            components: list[dict[str, Any]],
        ) -> ToolReturn:
            """Upsert components in an existing A2UI v1.0 surface by component `id`."""
            _validate_model_surface_id(surface_id)
            try:
                event = await emit_update_components(ctx, surface_id, components=components)
            except (A2uiError, ValidationError, ValueError, TypeError) as exc:
                raise ModelRetry(_format_validation_error(exc)) from exc
            return ToolReturn(
                f"Updated {len(components)} component(s) on A2UI v1.0 surface {surface_id!r}.",
                metadata={"ara_a2ui_snapshot": event.operations[0]},
            )

        @toolset.tool
        async def a2ui_update_data_model(
            ctx: RunContext[Any],
            surface_id: str,
            value: Any,
            path: str = "/",
        ) -> ToolReturn:
            """Update (or explicitly delete with `value=null`) a JSON Pointer path in an A2UI v1.0 surface."""
            _validate_model_surface_id(surface_id)
            try:
                event = await emit_update_data_model(ctx, surface_id, path=path, value=value)
            except (A2uiError, ValidationError, ValueError, TypeError) as exc:
                raise ModelRetry(_format_validation_error(exc)) from exc
            return ToolReturn(
                f"Updated dataModel path {path!r} on A2UI v1.0 surface {surface_id!r}.",
                metadata={"ara_a2ui_snapshot": event.operations[0]},
            )

        @toolset.tool
        async def a2ui_delete_surface(
            ctx: RunContext[Any],
            surface_id: str,
        ) -> ToolReturn:
            """Delete an existing A2UI v1.0 surface from the user's interface."""
            _validate_model_surface_id(surface_id)
            try:
                event = await emit_delete_surface(ctx, surface_id)
            except (A2uiError, ValidationError, ValueError, TypeError) as exc:
                raise ModelRetry(_format_validation_error(exc)) from exc
            return ToolReturn(
                f"Deleted A2UI v1.0 surface {surface_id!r}.",
                metadata={"ara_a2ui_snapshot": event.operations[0]},
            )

        self._toolset = toolset

    def get_instructions(self) -> str | None:
        return _A2UI_INSTRUCTIONS if self.include_instructions else None

    def get_toolset(self) -> FunctionToolset[Any]:
        return self._toolset


# ── Dynamic Canvas Capability (Per-Run) ──────────────────────────────────────

_OUTER_TOOL_CALL_ID_VAR: ContextVar[str | None] = ContextVar("ara_outer_tool_call_id", default=None)
_OUTER_CALL_ORDINAL_VAR: ContextVar[list[int] | None] = ContextVar("ara_outer_call_ordinal", default=None)


def _build_canvas_instructions() -> str:
    return (
        "You have Dynamic Canvas & A2UI v1.0 tools (`render_surface`, `update_surface`, "
        "`promote_surface`, `arrange_canvas`, `manage_canvas_pages`, `remove_surface`, `read_canvas`, "
        "`search_ui_components`, `describe_ui_components`, "
        "`search_canvas_templates`, `describe_canvas_template`, `apply_canvas_template`, "
        "`save_canvas_template`). Prefer A2UI surfaces over walls of text "
        "whenever charts, maps, diagrams, tables, KPIs, or interactive controls make the answer "
        "clearer—don't wait for the user to ask for specific components or ask permission just to "
        "choose a layout.\n"
        "Where to interact and render:\n"
        "- **Blocking mid-turn questions:** Use `ask_user` (pauses the turn and cleans up once "
        "answered)—do NOT use inline A2UI for blocking questions.\n"
        "- `target=\"inline\"`: quick, single-glance views or one-shot confirmations/actions anchored "
        "in chat. Frozen once rendered (cannot be updated in place; may only be promoted to Canvas "
        "or removed via `remove_surface` if superseded).\n"
        "- `target=\"canvas\"`: multi-view, dense, or living workspaces beside chat—dashboards, maps, "
        "tabbed views, sortable tables, diagrams, multi-step checklists, interactive calculators, or "
        "anything you will revise across turns or want visible while chat scrolls. Revise existing "
        "Canvas tiles with `update_surface` instead of spawning duplicates, and pick tile `size` to "
        "match density (`compact` for KPIs/status, `normal` default, `wide` for charts, maps, tables, "
        "or side-by-side panels). Moving from Canvas back to chat is not allowed.\n"
        "- **Multi-page Canvases:** Organize multi-view boards into named pages by passing `page_id` "
        "(and optional `page_title`) on `render_surface` / `promote_surface` (auto-creates new pages), "
        "or use `manage_canvas_pages` to create, rename, reorder, remove pages, or move tiles between "
        "pages. Omit `page_id` for simple single-page Canvases.\n"
        "- **Canvas templates:** When a saved Canvas template fits the user's request (listed in the "
        "manifest or found via `search_canvas_templates`), call `describe_canvas_template(name)` and "
        "`apply_canvas_template(name, data=..., mode=...)` (`replace`, `append`, or `new_page`) instead "
        "of rebuilding layout from scratch; soup-to-nuts templates (`readyOutOfBox=true`) can be shown "
        "with zero `data`. When the user asks to save a Canvas for reuse, call `save_canvas_template`.\n"
        "- **MCP tool bindings (`tool_bindings`):** Bind button action names directly to active MCP tools "
        "(`{action_name: {tool, input_map?, result_path?, loading_path?, error_path?, on_load?, refresh_on?, mirror?}}`). "
        "Human clicks invoke the MCP tool directly (0 LLM tokens), and when you call that MCP tool, "
        "the bound Canvas tile mirrors inputs, running state, and results live.\n"
        "- In `update_surface`, pass `components` to upsert components by `id`, `remove_component_ids` "
        "to delete non-root components, `data_model` to replace the dataModel, or `data_model_path` "
        "+ `data_model_value` (`null` deletes the path).\n"
        f"{_A2UI_DESIGN_AND_CATALOG_RULES}"
    )


_CANVAS_INSTRUCTIONS = _build_canvas_instructions()


@dataclass(kw_only=True)
class CanvasCommitEvent(CapabilityEvent, namespace="ara_a2ui"):
    """Emit an atomic server-committed `CUSTOM("ara.canvas.commit")` event on the AG-UI stream."""

    commit: CanvasCommit
    already_journaled: bool = False

    def to_agui_event(self) -> Any:
        from ag_ui.core import CustomEvent
        from ara.core.canvas import CANVAS_COMMIT_EVENT_NAME

        ev = CustomEvent(
            name=CANVAS_COMMIT_EVENT_NAME,
            value=self.commit.to_wire_value(),
        )
        if self.already_journaled:
            object.__setattr__(ev, "_ara_already_journaled", True)
        return ev


class SurfaceToolResult(BaseModel):
    """Typed return schema for `render_surface`, `update_surface`, `promote_surface`, `remove_surface`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    hint: str | None = None
    instance_id: str | None = None
    surface_id: str | None = None
    placement: str | None = None
    page_id: str | None = None
    content_rev: int | None = None
    layout_rev: int | None = None
    current_content_rev: int | None = None
    current_layout_rev: int | None = None
    valid_component_ids: list[str] = Field(default_factory=list)
    active_tile_count: int | None = None
    max_tiles: int | None = None
    component_ids: list[str] = Field(default_factory=list)
    already_on_canvas: bool | None = None


class CanvasToolResult(BaseModel):
    """Typed return schema for `arrange_canvas`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    hint: str | None = None
    layout_rev: int | None = None
    current_layout_rev: int | None = None
    order: list[str] = Field(default_factory=list)


class CanvasReadResult(BaseModel):
    """Typed return schema for `read_canvas`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    canvas_rev: int = 0
    layout_rev: int = 0
    user_arranged: bool = False
    total_canvas_tiles: int = 0
    pages: list[dict[str, Any]] = Field(default_factory=list)
    tiles: list[dict[str, Any]] = Field(default_factory=list)
    recent_inline: list[dict[str, Any]] = Field(default_factory=list)
    surface: dict[str, Any] | None = None


class CanvasPageToolResult(BaseModel):
    """Typed return schema for `manage_canvas_pages`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    hint: str | None = None
    action: str | None = None
    page_id: str | None = None
    layout_rev: int | None = None
    pages: list[dict[str, Any]] = Field(default_factory=list)


class SurfaceActionTestResult(BaseModel):
    """Typed dry-run return schema for `test_surface_action`."""

    ok: bool
    mode: Literal["code", "code+prompt", "prompt"] | None = None
    handled: bool = False
    data_model: dict[str, Any] | None = None
    title: str | None = None
    message: str | None = None
    prompt: str | None = None
    valid_update: bool = True
    error: str | None = None


class CanvasTemplateSearchResult(BaseModel):
    """Typed return schema for `search_canvas_templates`."""

    ok: bool = True
    templates: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)


class CanvasTemplateDescribeResult(BaseModel):
    """Typed return schema for `describe_canvas_template`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    template: dict[str, Any] | None = None


class CanvasTemplateApplyResult(BaseModel):
    """Typed return schema for `apply_canvas_template`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    hint: str | None = None
    template_name: str | None = None
    mode: str | None = None
    layout_rev: int | None = None
    tiles: list[dict[str, Any]] = Field(default_factory=list)


class CanvasTemplateSaveResult(BaseModel):
    """Typed return schema for `save_canvas_template`."""

    ok: bool
    code: str | None = None
    message: str | None = None
    hint: str | None = None
    name: str | None = None
    scope: str | None = None
    path: str | None = None
    tile_count: int | None = None
    skipped_extension_tiles: list[str] = Field(default_factory=list)


@dataclass(kw_only=True)
class CanvasCapability(AbstractCapability[Any]):
    """Per-run Pydantic AI capability exposing Dynamic Canvas tools + dynamic manifest.

    Instantiated per run so each thread gets isolated state, outer `run_code`
    anchoring, and cache-friendly `InstructionPart(..., on_change="append")` manifests.
    """

    thread_id: str
    on_render: Callable[..., Awaitable[tuple[SurfaceToolResult, CanvasCommit | None]]]
    on_update: Callable[..., Awaitable[tuple[SurfaceToolResult, CanvasCommit | None]]]
    on_promote: Callable[..., Awaitable[tuple[SurfaceToolResult, CanvasCommit | None]]]
    on_arrange: Callable[..., Awaitable[tuple[CanvasToolResult, CanvasCommit | None]]]
    on_remove: Callable[..., Awaitable[tuple[SurfaceToolResult, CanvasCommit | None]]]
    on_read: Callable[..., Awaitable[CanvasReadResult]]
    get_manifest: Callable[[], str]
    get_turn_index: Callable[[], int]
    on_test_action: Callable[..., Awaitable[SurfaceActionTestResult]] | None = None
    on_manage_pages: Callable[..., Awaitable[tuple[CanvasPageToolResult, CanvasCommit | None]]] | None = None
    on_search_templates: Callable[..., Awaitable[CanvasTemplateSearchResult]] | None = None
    on_describe_template: Callable[..., Awaitable[CanvasTemplateDescribeResult]] | None = None
    on_apply_template: Callable[..., Awaitable[tuple[CanvasTemplateApplyResult, CanvasCommit | None]]] | None = None
    on_save_template: Callable[..., Awaitable[CanvasTemplateSaveResult]] | None = None
    allow_save_templates: bool = True
    id: str = "ara_canvas"
    include_instructions: bool = True
    _toolset: FunctionToolset[Any] = field(init=False, repr=False)

    def _current_anchor(self, ctx: RunContext[Any]) -> TranscriptAnchor:
        from ara.core.canvas import TranscriptAnchor

        outer_id = _OUTER_TOOL_CALL_ID_VAR.get()
        ord_box = _OUTER_CALL_ORDINAL_VAR.get()
        if outer_id is not None and ord_box is not None:
            ordinal = ord_box[0]
            ord_box[0] += 1
            return TranscriptAnchor(
                tool_call_id=outer_id,
                ordinal=ordinal,
                turn_index=self.get_turn_index(),
            )
        return TranscriptAnchor(
            tool_call_id=ctx.tool_call_id,
            ordinal=0,
            turn_index=self.get_turn_index(),
        )

    async def wrap_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: Any,
        tool_def: Any,
        args: Any,
        handler: Any,
    ) -> Any:
        # Capture the outer top-level tool_call_id (especially `run_code`) so nested
        # CodeMode calls anchor onto the persisted `ToolCallPart.tool_call_id`.
        if _OUTER_TOOL_CALL_ID_VAR.get() is None and getattr(call, "tool_call_id", None):
            t1 = _OUTER_TOOL_CALL_ID_VAR.set(call.tool_call_id)
            t2 = _OUTER_CALL_ORDINAL_VAR.set([0])
            try:
                return await handler(args)
            finally:
                _OUTER_TOOL_CALL_ID_VAR.reset(t1)
                _OUTER_CALL_ORDINAL_VAR.reset(t2)
        return await handler(args)

    def __post_init__(self) -> None:
        toolset: FunctionToolset[Any] = FunctionToolset(id=self.id)

        @toolset.tool
        async def render_surface(
            ctx: RunContext[Any],
            surface_id: str,
            target: Literal["inline", "canvas"],
            components: list[dict[str, Any]],
            data_model: dict[str, Any] | None = None,
            title: str | None = None,
            size: Literal["compact", "normal", "wide"] = "normal",
            page_id: str | None = None,
            page_title: str | None = None,
            after_id: str | None = None,
            op_id: str | None = None,
            handler_code: str | None = None,
            tool_bindings: dict[str, dict[str, Any]] | None = None,
        ) -> SurfaceToolResult:
            """Create a new A2UI v1.0 surface inline (`inline`: quick single-glance, frozen) or on Canvas (`canvas`: dense/multi-view/live). Pass `page_id` (and optional `page_title`) to place a Canvas tile on a named page (auto-creates new pages). Start `root` with a `Column` (not `Card`). Optional `handler_code` attaches sandboxed Python button logic; optional `tool_bindings` maps button actions 1:1 to MCP tools."""
            anchor = self._current_anchor(ctx) if target == "inline" else None
            res, commit = await self.on_render(
                surface_id=surface_id,
                target=target,
                title=title,
                components=components,
                data_model=data_model,
                size=size,
                page_id=page_id,
                page_title=page_title,
                after_id=after_id,
                anchor=anchor,
                op_id=op_id,
                handler_code=handler_code,
                tool_bindings=tool_bindings,
            )
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

        @toolset.tool
        async def update_surface(
            ctx: RunContext[Any],
            surface_id: str,
            expected_content_rev: int,
            components: list[dict[str, Any]] | None = None,
            data_model: dict[str, Any] | None = None,
            data_model_path: str | None = None,
            data_model_value: Any = None,
            remove_component_ids: list[str] | None = None,
            title: str | None = None,
            handler_code: str | None = None,
            tool_bindings: dict[str, dict[str, Any]] | None = None,
        ) -> SurfaceToolResult:
            """Update an existing live Canvas tile's A2UI v1.0 components, dataModel, sandboxed `handler_code`, or `tool_bindings` (rejected for frozen inline cards)."""
            res, commit = await self.on_update(
                surface_id=surface_id,
                expected_content_rev=expected_content_rev,
                title=title,
                components=components,
                data_model=data_model,
                data_model_path=data_model_path,
                data_model_value=data_model_value,
                has_data_model_path=data_model_path is not None,
                remove_component_ids=remove_component_ids,
                handler_code=handler_code,
                has_handler_code=handler_code is not None,
                tool_bindings=tool_bindings,
                has_tool_bindings=tool_bindings is not None,
            )
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

        @toolset.tool
        async def promote_surface(
            ctx: RunContext[Any],
            surface_id: str,
            size: Literal["compact", "normal", "wide"] | None = None,
            page_id: str | None = None,
            page_title: str | None = None,
            after_id: str | None = None,
            before_id: str | None = None,
        ) -> SurfaceToolResult:
            """Move an inline chat card onto the live Canvas (one-way; leaves a link pill in chat)."""
            res, commit = await self.on_promote(
                surface_id=surface_id,
                size=size,
                page_id=page_id,
                page_title=page_title,
                after_id=after_id,
                before_id=before_id,
            )
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

        @toolset.tool
        async def arrange_canvas(
            ctx: RunContext[Any],
            expected_layout_rev: int,
            order: list[str] | None = None,
            sizes: dict[str, Literal["compact", "normal", "wide"]] | None = None,
            page_id: str | None = None,
            move_tiles: dict[str, str] | None = None,
        ) -> CanvasToolResult:
            """Reorder, resize, and/or move active Canvas tiles across pages atomically."""
            res, commit = await self.on_arrange(
                expected_layout_rev=expected_layout_rev,
                order=order,
                sizes=sizes,
                page_id=page_id,
                move_tiles=move_tiles,
            )
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

        if self.on_manage_pages is not None:

            @toolset.tool
            async def manage_canvas_pages(
                ctx: RunContext[Any],
                action: Literal["create", "rename", "reorder", "remove", "move_tile"],
                page_id: str | None = None,
                title: str | None = None,
                page_order: list[str] | None = None,
                surface_id: str | None = None,
                target_page_id: str | None = None,
                target_page_title: str | None = None,
                move_tiles_to: str | None = None,
                after_page_id: str | None = None,
            ) -> CanvasPageToolResult:
                """Create, rename, reorder, or remove Canvas pages, or move a tile between pages."""
                assert self.on_manage_pages is not None
                res, commit = await self.on_manage_pages(
                    action=action,
                    page_id=page_id,
                    title=title,
                    page_order=page_order,
                    surface_id=surface_id,
                    target_page_id=target_page_id,
                    target_page_title=target_page_title,
                    move_tiles_to=move_tiles_to,
                    after_page_id=after_page_id,
                )
                if commit is not None:
                    await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
                return res

        @toolset.tool
        async def remove_surface(
            ctx: RunContext[Any],
            surface_id: str,
        ) -> SurfaceToolResult:
            """Permanently remove an inline or Canvas surface you created."""
            res, commit = await self.on_remove(surface_id=surface_id)
            if commit is not None:
                await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
            return res

        @toolset.tool(metadata={"read_only": True})
        async def read_canvas(
            ctx: RunContext[Any],
            surface_id: str | None = None,
            offset: int = 0,
            limit: int = 20,
        ) -> CanvasReadResult:
            """Inspect the Canvas inventory or full component details of one surface (read-only)."""
            return await self.on_read(surface_id=surface_id, offset=offset, limit=limit)

        @toolset.tool(metadata={"read_only": True})
        async def test_surface_action(
            ctx: RunContext[Any],
            surface_id: str,
            action: str,
            state: dict[str, Any] | None = None,
            context: dict[str, Any] | None = None,
        ) -> SurfaceActionTestResult:
            """Dry-run a surface's `handler_code` in Monty against synthetic `state`/`context` and validate returned updates without mutating the Canvas (read-only)."""
            del ctx
            if self.on_test_action is None:
                return SurfaceActionTestResult(ok=False, error="Surface handler testing is unavailable.")
            return await self.on_test_action(
                surface_id=surface_id,
                action=action,
                state=state,
                context=context,
            )

        @toolset.tool(name="search_ui_components", metadata={"read_only": True})
        async def _search_ui_components(
            ctx: RunContext[Any],
            query: str = "",
            category: str | None = None,
        ) -> UIComponentSearchResult:
            """Search available A2UI Basic + Ara visualization components by intent or category (read-only)."""
            del ctx
            return search_ui_components(query=query, category=category)

        @toolset.tool(name="describe_ui_components", metadata={"read_only": True})
        async def _describe_ui_components(
            ctx: RunContext[Any],
            names: list[str],
        ) -> UIComponentDescribeResult:
            """Return exact prop schemas and JSON examples for named A2UI components (read-only)."""
            del ctx
            return describe_ui_components(names)

        if self.on_search_templates is not None:

            @toolset.tool(metadata={"read_only": True})
            async def search_canvas_templates(
                ctx: RunContext[Any],
                query: str = "",
                tag: str | None = None,
            ) -> CanvasTemplateSearchResult:
                """Search available reusable Canvas templates across workspace, user, and packages (read-only)."""
                del ctx
                assert self.on_search_templates is not None
                return await self.on_search_templates(query=query, tag=tag)

        if self.on_describe_template is not None:

            @toolset.tool(metadata={"read_only": True})
            async def describe_canvas_template(
                ctx: RunContext[Any],
                name: str,
            ) -> CanvasTemplateDescribeResult:
                """Inspect a Canvas template's tiles, default dataModel keys, inputs_schema, and prompt_hint (read-only)."""
                del ctx
                assert self.on_describe_template is not None
                return await self.on_describe_template(name=name)

        if self.on_apply_template is not None:

            @toolset.tool
            async def apply_canvas_template(
                ctx: RunContext[Any],
                name: str,
                data: dict[str, Any] | None = None,
                mode: Literal["replace", "append", "new_page"] | None = None,
                tile_ids: list[str] | None = None,
                page_id: str | None = None,
                page_title: str | None = None,
            ) -> CanvasTemplateApplyResult:
                """Mount a saved Canvas template onto the Canvas atomically (`replace`, `append`, or `new_page`). Omit `data` for soup-to-nuts canned templates, or pass per-tile data overrides."""
                assert self.on_apply_template is not None
                res, commit = await self.on_apply_template(
                    name=name,
                    data=data,
                    mode=mode,
                    tile_ids=tile_ids,
                    page_id=page_id,
                    page_title=page_title,
                )
                if commit is not None:
                    await ctx.emit(CanvasCommitEvent(commit=commit, already_journaled=True))
                return res

        if self.allow_save_templates and self.on_save_template is not None:

            @toolset.tool
            async def save_canvas_template(
                ctx: RunContext[Any],
                name: str,
                title: str | None = None,
                description: str = "",
                tags: list[str] | None = None,
                scope: Literal["workspace", "user"] = "workspace",
                tile_ids: list[str] | None = None,
                page_id: str | None = None,
                include_data: bool = True,
                default_mode: Literal["replace", "append", "new_page"] = "replace",
                prompt_hint: str | None = None,
                inputs_schema: dict[str, Any] | None = None,
                overwrite: bool = False,
            ) -> CanvasTemplateSaveResult:
                """Save the current live Canvas (all pages, one `page_id`, or selected tiles) as a reusable YAML template in `.ara/canvases/` (workspace) or `~/.ara/canvases/` (user)."""
                del ctx
                assert self.on_save_template is not None
                return await self.on_save_template(
                    name=name,
                    title=title,
                    description=description,
                    tags=tags,
                    scope=scope,
                    tile_ids=tile_ids,
                    page_id=page_id,
                    include_data=include_data,
                    default_mode=default_mode,
                    prompt_hint=prompt_hint,
                    inputs_schema=inputs_schema,
                    overwrite=overwrite,
                )

        self._toolset = toolset

    def _dynamic_manifest(self) -> InstructionPart | None:
        manifest = self.get_manifest()
        if not manifest:
            return None
        return InstructionPart(
            manifest,
            dynamic=True,
            on_change="append",
            name="ara_canvas_manifest",
        )

    def get_instructions(self) -> Any:
        if not self.include_instructions:
            return None
        return [
            InstructionPart(_CANVAS_INSTRUCTIONS, dynamic=False, name="ara_a2ui_static"),
            self._dynamic_manifest,
        ]

    def get_toolset(self) -> FunctionToolset[Any]:
        return self._toolset
