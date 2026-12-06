"""Server-owned Dynamic Canvas domain model, state machine.

100% UI-framework-free (only stdlib + Pydantic). Both `ara-web` and `ara-tui`
render projections committed here via `CUSTOM("ara.canvas.commit")` events and
thread snapshot hydration.
"""

from __future__ import annotations

import copy
import re
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from unicodedata import category
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from pydantic_core import to_json, to_jsonable_python

from ara.core.a2ui import (
    BASIC_CATALOG_ID,
    build_create_surface,
    build_update_data_model,
    extract_button_actions,
    extract_surface_summary,
    scope_component_ids,
    validate_a2ui_messages,
    validate_surface_topology,
)
from ara.core.canvas_bindings import ToolBinding, validate_tool_bindings
from ara.core.canvas_presence import apply_data_model_patch

CANVAS_COMMIT_EVENT_NAME = "ara.canvas.commit"
_UNSET: Any = object()

MAX_CANVAS_TILES = 48
MAX_CANVAS_PAGES = 12
MAX_INLINE_SURFACES = 64
MAX_SURFACE_PAYLOAD_BYTES = 128 * 1024
MAX_TURN_CHECKPOINTS = 64
MAX_OP_IDS = 256
UNDO_WINDOW_SECONDS = 10.0

DEFAULT_PAGE_ID = "main"
DEFAULT_PAGE_TITLE = "Main"
PAGE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")

SurfacePlacement = Literal["inline", "canvas", "removed"]
TileKind = Literal["a2ui", "mcp-app"]
TileSize = Literal["compact", "normal", "wide"]
OwnerKind = Literal["model", "extension"]
RevealHint = Literal["none", "auto", "user"]
CommitOp = Literal[
    "render",
    "update",
    "promote",
    "arrange",
    "reset_layout",
    "remove",
    "restore",
    "stale",
    "interaction",
    "apply_template",
    "pages",
]
CommitActor = Literal["model", "extension", "user", "system"]

_FORBIDDEN_DATA_MODEL_KEYS = frozenset({"__proto__", "constructor", "prototype"})


class CanvasError(Exception):
    """Structured domain error raised by `ThreadSurfaceState` transitions."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        hint: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details: dict[str, Any] = details or {}

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": False, "code": self.code, "message": self.message}
        if self.hint:
            out["hint"] = self.hint
        if self.details:
            out.update(self.details)
        return out


# ── Models ───────────────────────────────────────────────────────────────────


class TranscriptAnchor(BaseModel):
    """Stable anchor tying an inline surface (and its promotion pill) to a transcript row."""

    tool_call_id: str | None = None
    ordinal: int = 0
    turn_index: int = 0


class ExtensionBinding(BaseModel):
    """Runtime/generation ownership binding for extension-authored surfaces."""

    model_config = ConfigDict(populate_by_name=True)

    extension_name: str
    runtime_id: str
    ext_instance_uid: str
    generation_id: int
    component_scope_prefix: str = ""
    declared_actions: list[str] = Field(default_factory=list)
    button_actions: dict[str, str] = Field(default_factory=dict, alias="buttonActions")


class SurfaceInteraction(BaseModel):
    """Non-mutating user interaction status rendered outside frozen inline content."""

    action_id: str
    label: str = ""
    status: Literal["pending", "sent", "queued", "completed", "failed", "expired"] = "sent"
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class A2UIPayload(BaseModel):
    """Official Google A2UI v1.0 Basic Catalog tile/card payload."""

    model_config = ConfigDict(populate_by_name=True)

    kind: Literal["a2ui"] = "a2ui"
    catalog_id: str = Field(default=BASIC_CATALOG_ID, alias="catalogId")
    title: str | None = None
    components: list[dict[str, Any]] = Field(default_factory=list)
    data_model: dict[str, Any] = Field(default_factory=dict, alias="dataModel")
    initial_data_model: dict[str, Any] | None = Field(default=None, alias="initialDataModel")
    handler_code: str | None = Field(default=None, alias="handlerCode")
    tool_bindings: dict[str, ToolBinding] = Field(default_factory=dict, alias="toolBindings")
    trusted_template: bool = Field(default=False, alias="trustedTemplate")
    send_data_model: bool = Field(default=False, alias="sendDataModel")


class McpAppPayload(BaseModel):
    """MCP Apps (SEP-1865) tile envelope (Phase 3 host executes `resource_uri`)."""

    kind: Literal["mcp-app"] = "mcp-app"
    title: str | None = None
    server_name: str
    resource_uri: str
    summary_components: list[dict[str, Any]] = Field(default_factory=list)
    descriptor: dict[str, Any] = Field(default_factory=dict)


SurfacePayload = Annotated[A2UIPayload | McpAppPayload, Field(discriminator="kind")]


def normalize_page_id(raw: str) -> str:
    """Validate and normalize a Canvas page slug."""
    cleaned = raw.strip().lower()
    if not cleaned or not PAGE_ID_RE.fullmatch(cleaned):
        raise CanvasError(
            "invalid_page_id",
            f"Invalid page_id {raw!r}. Use lowercase letters, digits, '-' or '_' (1-48 chars).",
        )
    return cleaned


def default_page_title(page_id: str) -> str:
    """Derive a clean human title from a page slug."""
    if page_id == DEFAULT_PAGE_ID:
        return DEFAULT_PAGE_TITLE
    return page_id.replace("-", " ").replace("_", " ").strip().title() or DEFAULT_PAGE_TITLE


def slugify_page_title(title: str) -> str:
    """Convert a human page title into a valid page slug."""
    slug = re.sub(r"[^a-z0-9_-]+", "-", title.strip().lower()).strip("-_")[:48]
    if not slug or not slug[0].isalnum():
        slug = "page"
    return slug


class SurfaceRecord(BaseModel):
    """Canonical server-owned surface record (inline card, live Canvas tile, or retired)."""

    model_config = ConfigDict(populate_by_name=True)

    instance_id: str
    surface_id: str
    owner_kind: OwnerKind
    placement: SurfacePlacement
    content_rev: int = 1
    size: TileSize = "normal"
    page_id: str = Field(default=DEFAULT_PAGE_ID, alias="pageId")
    payload: SurfacePayload
    anchor: TranscriptAnchor | None = None
    extension_binding: ExtensionBinding | None = None
    stale: bool = False
    last_interaction: SurfaceInteraction | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    removed_at: datetime | None = None


class CanvasPage(BaseModel):
    """One named page inside a multi-page thread Canvas."""

    id: str = DEFAULT_PAGE_ID
    title: str = DEFAULT_PAGE_TITLE
    order: list[str] = Field(default_factory=list)


class CanvasLayout(BaseModel):
    """Per-thread ordered Canvas layout with first-class pages."""

    order: list[str] = Field(default_factory=list)
    pages: list[CanvasPage] = Field(default_factory=list)
    layout_rev: int = 0
    user_arranged: bool = False

    @model_validator(mode="after")
    def _ensure_pages_and_order(self) -> CanvasLayout:
        if not self.pages:
            self.pages = [CanvasPage(id=DEFAULT_PAGE_ID, title=DEFAULT_PAGE_TITLE, order=list(self.order))]
        else:
            seen_pages: set[str] = set()
            deduped_pages: list[CanvasPage] = []
            seen_tiles: set[str] = set()
            for page in self.pages:
                if page.id in seen_pages:
                    continue
                seen_pages.add(page.id)
                clean_order: list[str] = []
                for iid in page.order:
                    if iid not in seen_tiles:
                        seen_tiles.add(iid)
                        clean_order.append(iid)
                page.order = clean_order
                deduped_pages.append(page)
            self.pages = deduped_pages or [CanvasPage(id=DEFAULT_PAGE_ID, title=DEFAULT_PAGE_TITLE)]
            # Absorb any legacy order entries missing from pages into the first page.
            for iid in self.order:
                if iid not in seen_tiles:
                    seen_tiles.add(iid)
                    self.pages[0].order.append(iid)
        self.sync_order()
        return self

    def sync_order(self) -> None:
        self.order = [iid for p in self.pages for iid in p.order]

    def get_page(self, page_id: str) -> CanvasPage | None:
        for p in self.pages:
            if p.id == page_id:
                return p
        return None

    def default_page(self) -> CanvasPage:
        return self.get_page(DEFAULT_PAGE_ID) or self.pages[0]

    def page_for_tile(self, instance_id: str) -> CanvasPage | None:
        for p in self.pages:
            if instance_id in p.order:
                return p
        return None


class TurnSurfaceCheckpoint(BaseModel):
    """Compact per-turn checkpoint enabling faithful turn-N fork reconstruction."""

    turn_index: int
    layout: CanvasLayout
    # instance_id -> (placement, size, content_rev)
    surface_states: dict[str, tuple[SurfacePlacement, TileSize, int]] = Field(default_factory=dict)


class UndoEntry(BaseModel):
    """Short-lived server-side undo token for user-dismissed Canvas tiles."""

    token: str
    instance_id: str
    previous_index: int
    previous_size: TileSize
    previous_page_id: str = DEFAULT_PAGE_ID
    expires_at_epoch: float


class CanvasCommit(BaseModel):
    """Atomic committed state delta emitted over AG-UI `CUSTOM("ara.canvas.commit")`."""

    model_config = ConfigDict(populate_by_name=True)

    version: Literal[1] = 1
    thread_id: str
    canvas_rev: int
    op: CommitOp
    actor: CommitActor
    reveal_hint: RevealHint = "none"
    reveal_page_id: str | None = Field(default=None, alias="revealPageId")
    surface: SurfaceRecord | None = None
    surfaces: list[SurfaceRecord] | None = None
    layout: CanvasLayout

    def to_wire_value(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "version": self.version,
            "threadId": self.thread_id,
            "canvasRev": self.canvas_rev,
            "op": self.op,
            "actor": self.actor,
            "revealHint": self.reveal_hint,
            "layout": _layout_to_wire(self.layout),
        }
        if self.reveal_page_id is not None:
            out["revealPageId"] = self.reveal_page_id
        if self.surface is not None:
            out["surface"] = _surface_to_wire(self.surface)
        if self.surfaces is not None:
            out["surfaces"] = [_surface_to_wire(s) for s in self.surfaces]
        return out


# ── Component ID Normalization & Server-Side Patching ────────────────────────


def _validate_data_model_keys(value: Any) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key in _FORBIDDEN_DATA_MODEL_KEYS:
                raise ValueError(f"Forbidden dataModel key {key!r}")
            _validate_data_model_keys(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _validate_data_model_keys(child)


def _build_validated_a2ui_payload(
    surface_id: str,
    *,
    root: Any | None = None,
    components: Sequence[Any] | None = None,
    data_model: dict[str, Any] | None = None,
    send_data_model: bool = False,
    catalog_id: str = BASIC_CATALOG_ID,
    title: str | None = None,
    scope_prefix: str | None = None,
    handler_code: str | None = None,
    tool_bindings: Mapping[str, Any] | None = None,
    trusted_template: bool = False,
) -> tuple[A2UIPayload, dict[str, str]]:
    """Build and strictly validate a canonical A2UI v1.0 Basic Catalog payload."""
    from a2ui.core.exceptions import A2uiError
    from ara.core.surface_runtime import SurfaceHandlerError, validate_handler_code

    validated_handler_code: str | None = None
    if handler_code is not None and handler_code.strip():
        try:
            validated_handler_code = validate_handler_code(handler_code)
        except SurfaceHandlerError as exc:
            raise CanvasError(
                "invalid_handler_code",
                str(exc),
                hint="Define a top-level sync function `def handle_action(action, state, context):` returning a dict or None.",
            ) from exc

    try:
        validated_bindings = validate_tool_bindings(tool_bindings)
    except (ValidationError, ValueError, TypeError) as exc:
        raise CanvasError(
            "invalid_tool_bindings",
            f"Invalid `tool_bindings` ({type(exc).__name__}): {exc}",
            hint="Map action names to `{tool, input_map?, result_path?, loading_path?, error_path?, refresh_on?, on_load?}`.",
        ) from exc

    try:
        _validate_data_model_keys(data_model)
        create_op = build_create_surface(
            surface_id,
            root=root,
            components=components,
            data_model=data_model,
            send_data_model=send_data_model,
            catalog_id=catalog_id,
            validate=True,
        )
        _validate_data_model_keys(create_op["createSurface"].get("dataModel"))
    except (A2uiError, ValidationError, ValueError, TypeError) as exc:
        raise CanvasError(
            "invalid_payload",
            f"Invalid A2UI v1.0 payload ({type(exc).__name__}): {exc}",
            hint=(
                "Provide a flat adjacency list of A2UI v1.0 components with unique snake_case/alphanumeric `id` values "
                "(NO hyphens `-`), PascalCase `component` names, and a `'root'` node. "
                "Call `describe_ui_components(names=[...])` to verify exact prop types and `variant` enums."
            ),
        ) from exc

    cs = create_op["createSurface"]
    raw_comps: list[dict[str, Any]] = list(cs.get("components") or [])
    if scope_prefix:
        final_comps, button_actions = scope_component_ids(raw_comps, prefix=scope_prefix)
    else:
        final_comps = raw_comps
        button_actions = extract_button_actions(final_comps)

    final_dm = copy.deepcopy(cs.get("dataModel") or {})
    if not isinstance(final_dm, dict):
        final_dm = {}
    resolved_title = title.strip() if isinstance(title, str) and title.strip() else None
    if resolved_title is None:
        resolved_title = extract_surface_summary([create_op])

    payload = A2UIPayload(
        catalog_id=str(cs.get("catalogId") or catalog_id),
        title=resolved_title,
        components=final_comps,
        data_model=final_dm,
        initial_data_model=copy.deepcopy(final_dm) if final_dm else None,
        handler_code=validated_handler_code,
        tool_bindings=validated_bindings,
        trusted_template=bool(trusted_template),
        send_data_model=bool(cs.get("sendDataModel", False)),
    )
    return payload, button_actions


def _apply_v1_data_model_update(
    surface_id: str,
    existing: A2UIPayload,
    *,
    path: str | None,
    value: Any,
) -> dict[str, Any]:
    """Apply an official A2UI v1.0 `updateDataModel` operation transactionally via `MessageProcessor`."""
    from a2ui.core.exceptions import A2uiError
    from a2ui.core.processing import MessageProcessor
    from ara.core.a2ui import get_supported_catalogs

    try:
        _validate_data_model_keys(value)
        if path and any(part in _FORBIDDEN_DATA_MODEL_KEYS for part in path.split("/")):
            raise ValueError("Forbidden dataModel path segment")
        create_op = build_create_surface(
            surface_id,
            components=existing.components,
            data_model=existing.data_model or None,
            send_data_model=existing.send_data_model,
            catalog_id=existing.catalog_id,
            validate=False,
        )
        upd_op = build_update_data_model(
            surface_id,
            path=path,
            value=value,
            catalog_id=existing.catalog_id,
            validate=True,
        )
        proc = MessageProcessor(get_supported_catalogs())
        try:
            proc.process_messages([create_op, upd_op])
            surf = proc.model.get_surface(surface_id)
            raw_dm = surf.data_model.get("/") if surf is not None else {}
            next_dm = copy.deepcopy(raw_dm) if isinstance(raw_dm, dict) else {}
        finally:
            proc.dispose()
        _validate_data_model_keys(next_dm)
        validate_surface_topology(existing.components, next_dm)
        return next_dm
    except (A2uiError, ValidationError, ValueError, TypeError) as exc:
        raise CanvasError(
            "invalid_payload",
            f"Invalid A2UI v1.0 dataModel update ({type(exc).__name__}): {exc}",
        ) from exc


def _merge_v1_components(
    existing_components: Sequence[dict[str, Any]],
    *,
    root: Any | None = None,
    upsert_components: Sequence[Any] | None = None,
    remove_component_ids: Sequence[str] | None = None,
    surface_id: str,
    catalog_id: str,
    scope_prefix: str = "",
) -> list[dict[str, Any]]:
    """Upsert and/or remove A2UI v1.0 components in an existing flat adjacency list."""
    from a2ui.core.exceptions import A2uiError
    from ara.core.a2ui import _normalize_components

    comp_map: dict[str, dict[str, Any]] = {}
    for c in existing_components:
        if isinstance(c, Mapping) and isinstance(c.get("id"), str):
            comp_map[c["id"]] = copy.deepcopy(dict(c))

    if remove_component_ids:
        for cid in remove_component_ids:
            if scope_prefix and cid != "root" and not cid.startswith(scope_prefix):
                cid = scope_prefix + cid
            if cid not in comp_map:
                raise CanvasError(
                    "component_not_found",
                    f"Component id {cid!r} not found in surface {surface_id!r}.",
                    hint="Call `read_canvas(surface_id)` to inspect valid component IDs.",
                    details={"valid_component_ids": list(comp_map.keys())},
                )
            if cid == "root":
                raise CanvasError(
                    "invalid_payload",
                    "Cannot remove the `'root'` component from an A2UI v1.0 surface.",
                )
            comp_map.pop(cid, None)

    if root is not None or upsert_components is not None:
        try:
            flat = _normalize_components(root=root, components=upsert_components)
        except (A2uiError, ValidationError, ValueError, TypeError) as exc:
            raise CanvasError(
                "invalid_payload",
                f"Invalid A2UI v1.0 components ({type(exc).__name__}): {exc}",
            ) from exc
        if flat:
            if scope_prefix:
                flat, _ = scope_component_ids(flat, prefix=scope_prefix, partial=True)
            if root is not None:
                comp_map.clear()
            for c in flat:
                cid = c.get("id")
                if not isinstance(cid, str) or not cid.strip():
                    raise CanvasError("invalid_payload", "Every A2UI v1.0 component requires a non-empty string `id`.")
                comp_map[cid] = copy.deepcopy(c)

    merged = list(comp_map.values())
    from ara.core.a2ui import resolve_catalog_id

    resolved_catalog_id = resolve_catalog_id(merged, requested=catalog_id)
    try:
        validate_a2ui_messages(
            [
                build_create_surface(
                    surface_id,
                    components=merged,
                    catalog_id=resolved_catalog_id,
                    validate=False,
                )
            ]
        )
    except (A2uiError, ValidationError, ValueError, TypeError) as exc:
        raise CanvasError(
            "invalid_payload",
            f"Updated A2UI v1.0 surface failed validation ({type(exc).__name__}): {exc}",
        ) from exc
    return merged


def _check_payload_size(payload: SurfacePayload) -> None:
    raw = to_json(payload.model_dump(mode="json", by_alias=True, exclude_none=True))
    if len(raw) > MAX_SURFACE_PAYLOAD_BYTES:
        raise CanvasError(
            "payload_too_large",
            f"Surface payload ({len(raw)} bytes) exceeds maximum ({MAX_SURFACE_PAYLOAD_BYTES} bytes).",
            hint="Reduce component count or truncate verbose text/table rows.",
        )


def collect_component_ids(components: Sequence[dict[str, Any]]) -> list[str]:
    return [component["id"] for component in components if isinstance(component.get("id"), str)]


def _manifest_token(value: Any, limit: int) -> str:
    text = re.sub(r"[\r\n\t]+", " ", str(value))
    escaped = "".join(ascii(ch)[1:-1] if category(ch)[0] == "C" or category(ch) in {"Zl", "Zp"} else ch for ch in text)
    return escaped[:limit]


def _layout_to_wire(layout: CanvasLayout) -> dict[str, Any]:
    return {
        "order": list(layout.order),
        "pages": [
            {"id": p.id, "title": p.title, "order": list(p.order)}
            for p in layout.pages
        ],
        "layoutRev": layout.layout_rev,
        "userArranged": layout.user_arranged,
    }


def _surface_to_wire(rec: SurfaceRecord) -> dict[str, Any]:
    removed_a2ui = rec.placement == "removed" and isinstance(rec.payload, A2UIPayload)
    exclude_fields: set[str] | None = None
    if isinstance(rec.payload, A2UIPayload):
        exclude_fields = {"handler_code"}
        if removed_a2ui:
            exclude_fields |= {"components", "data_model", "initial_data_model", "tool_bindings", "trusted_template"}
    payload = rec.payload.model_dump(
        mode="json", by_alias=True, exclude_none=True,
        exclude=exclude_fields,
    )
    if removed_a2ui:
        payload.update(components=[], dataModel={})
    elif isinstance(rec.payload, A2UIPayload) and rec.payload.handler_code:
        payload["hasHandlers"] = True
    out: dict[str, Any] = {
        "instanceId": rec.instance_id,
        "surfaceId": rec.surface_id,
        "ownerKind": rec.owner_kind,
        "placement": rec.placement,
        "contentRev": rec.content_rev,
        "size": rec.size,
        "pageId": rec.page_id,
        "payload": payload,
        "stale": rec.stale,
        "createdAt": rec.created_at.isoformat(),
        "updatedAt": rec.updated_at.isoformat(),
    }
    if rec.anchor is not None:
        out["anchor"] = {
            "toolCallId": rec.anchor.tool_call_id,
            "ordinal": rec.anchor.ordinal,
            "turnIndex": rec.anchor.turn_index,
        }
    if rec.extension_binding is not None:
        out["extensionName"] = rec.extension_binding.extension_name
    elif rec.owner_kind == "extension":
        out["extensionName"] = rec.surface_id.split(":", 1)[0]
    if rec.last_interaction is not None:
        out["lastInteraction"] = {
            "actionId": rec.last_interaction.action_id,
            "label": rec.last_interaction.label,
            "status": rec.last_interaction.status,
            "at": rec.last_interaction.at.isoformat(),
        }
    if rec.removed_at is not None:
        out["removedAt"] = rec.removed_at.isoformat()
    return out


# ── Thread Surface State Machine ─────────────────────────────────────────────


def _new_instance_id() -> str:
    return f"sf_{uuid4().hex[:16]}"


def _insert_into_order(
    order: list[str],
    instance_id: str,
    *,
    after_id: str | None = None,
    before_id: str | None = None,
    active_by_name: dict[str, str],
) -> list[str]:
    cleaned = [iid for iid in order if iid != instance_id]
    if after_id is not None and before_id is not None:
        raise CanvasError(
            "invalid_placement",
            "Specify at most one of `after_id` or `before_id`.",
        )
    if after_id is not None:
        target = active_by_name.get(after_id, after_id)
        if target in cleaned:
            idx = cleaned.index(target)
            cleaned.insert(idx + 1, instance_id)
            return cleaned
    if before_id is not None:
        target = active_by_name.get(before_id, before_id)
        if target in cleaned:
            idx = cleaned.index(target)
            cleaned.insert(idx, instance_id)
            return cleaned
    cleaned.append(instance_id)
    return cleaned


class ThreadSurfaceState(BaseModel):
    """Authoritative per-thread state for all inline and Canvas surfaces."""

    schema_version: Literal[1] = 1
    thread_id: str
    canvas_rev: int = 0
    surfaces: dict[str, SurfaceRecord] = Field(default_factory=dict)
    active_by_name: dict[str, str] = Field(default_factory=dict)
    layout: CanvasLayout = Field(default_factory=CanvasLayout)
    turn_checkpoints: list[TurnSurfaceCheckpoint] = Field(default_factory=list)
    checkpoint_floor_turn: int | None = None
    # instance_id -> {str(content_rev): SurfacePayload} for turn-N fork reconstruction
    revision_archive: dict[str, dict[str, SurfacePayload]] = Field(default_factory=dict)
    # Bounded op_id -> instance_id cache for idempotent render retries
    op_ids: dict[str, str] = Field(default_factory=dict)
    # Short-lived undo tokens for user-dismissed Canvas tiles
    undo_entries: dict[str, UndoEntry] = Field(default_factory=dict)

    # ── Lookups ──────────────────────────────────────────────────────────────

    def resolve_instance_id(self, ref: str) -> str | None:
        """Resolve either an immutable `instance_id` or an active logical `surface_id`."""
        cleaned = ref.strip()
        if not cleaned:
            return None
        if cleaned in self.surfaces:
            return cleaned
        return self.active_by_name.get(cleaned)

    def get_active(self, ref: str) -> SurfaceRecord | None:
        iid = self.resolve_instance_id(ref)
        if iid is None:
            return None
        rec = self.surfaces.get(iid)
        if rec is None or rec.placement == "removed":
            return None
        return rec

    def active_canvas_records(self) -> list[SurfaceRecord]:
        out: list[SurfaceRecord] = []
        for iid in self.layout.order:
            rec = self.surfaces.get(iid)
            if rec is not None and rec.placement == "canvas":
                out.append(rec)
        return out

    def active_inline_records(self) -> list[SurfaceRecord]:
        recs = [r for r in self.surfaces.values() if r.placement == "inline"]
        recs.sort(key=lambda r: (r.anchor.turn_index if r.anchor else 0, r.created_at, r.anchor.ordinal if r.anchor else 0))
        return recs

    def _archive_payload(self, instance_id: str, content_rev: int, payload: SurfacePayload) -> None:
        bucket = self.revision_archive.setdefault(instance_id, {})
        bucket[str(content_rev)] = payload.model_copy(deep=True)
        self._prune_archive()

    def _prune_archive(self) -> None:
        """Keep only revisions referenced by `turn_checkpoints` plus each active surface's current rev,
        and purge unanchored removed records that are no longer referenced by checkpoints or undos."""
        needed: dict[str, set[str]] = {}
        for cp in self.turn_checkpoints:
            for iid, (_pl, _sz, rev) in cp.surface_states.items():
                needed.setdefault(iid, set()).add(str(rev))
        for iid, rec in self.surfaces.items():
            if rec.placement != "removed":
                needed.setdefault(iid, set()).add(str(rec.content_rev))
        for iid in list(self.revision_archive):
            keep = needed.get(iid)
            if not keep:
                self.revision_archive.pop(iid, None)
                continue
            bucket = self.revision_archive[iid]
            for rev_key in list(bucket):
                if rev_key not in keep:
                    bucket.pop(rev_key, None)
            if not bucket:
                self.revision_archive.pop(iid, None)

        undo_ids = {u.instance_id for u in self.undo_entries.values()}
        for iid in list(self.surfaces):
            rec = self.surfaces[iid]
            if (
                rec.placement == "removed"
                and rec.anchor is None
                and iid not in needed
                and iid not in undo_ids
            ):
                self.surfaces.pop(iid, None)

    def _record_op_id(self, op_id: str, instance_id: str) -> None:
        self.op_ids[op_id] = instance_id
        if len(self.op_ids) > MAX_OP_IDS:
            oldest = next(iter(self.op_ids))
            self.op_ids.pop(oldest, None)

    def _prune_expired_undos(self, now_epoch: float | None = None) -> None:
        now = time.time() if now_epoch is None else now_epoch
        expired = [tok for tok, entry in self.undo_entries.items() if entry.expires_at_epoch <= now]
        for tok in expired:
            self.undo_entries.pop(tok, None)

    def _ensure_page(
        self,
        page_id: str | None,
        *,
        page_title: str | None = None,
    ) -> CanvasPage:
        """Return existing target page (or auto-create it within `MAX_CANVAS_PAGES`)."""
        if not page_id or not page_id.strip():
            page = self.layout.default_page()
            if page_title and page_title.strip() and page.title == DEFAULT_PAGE_TITLE and page.id == DEFAULT_PAGE_ID:
                page.title = page_title.strip()[:64]
            return page
        norm = normalize_page_id(page_id)
        existing = self.layout.get_page(norm)
        if existing is not None:
            if page_title and page_title.strip():
                existing.title = page_title.strip()[:64]
            return existing
        if len(self.layout.pages) >= MAX_CANVAS_PAGES:
            raise CanvasError(
                "page_limit_reached",
                f"Canvas already has {MAX_CANVAS_PAGES} pages.",
                hint="Reuse an existing page or remove an unused page first.",
            )
        title = (page_title or "").strip()[:64] or default_page_title(norm)
        created = CanvasPage(id=norm, title=title, order=[])
        self.layout.pages.append(created)
        return created

    def _pick_unique_page_id(self, base_slug: str) -> str:
        existing_ids = {p.id for p in self.layout.pages}
        base = slugify_page_title(base_slug)
        if base not in existing_ids:
            return base
        idx = 2
        while True:
            suffix = f"-{idx}"
            cand = f"{base[: 48 - len(suffix)]}{suffix}"
            if cand not in existing_ids:
                return cand
            idx += 1

    # ── Pure Transitions (return cloned updated state + CanvasCommit) ────────

    def render_surface(
        self,
        *,
        surface_id: str,
        target: Literal["inline", "canvas"],
        owner_kind: OwnerKind,
        actor: CommitActor,
        title: str | None = None,
        root: Any | None = None,
        components: Sequence[Any] | None = None,
        data_model: dict[str, Any] | None = None,
        handler_code: str | None = None,
        tool_bindings: Mapping[str, Any] | None = None,
        trusted_template: bool = False,
        send_data_model: bool = False,
        catalog_id: str = BASIC_CATALOG_ID,
        scope_prefix: str | None = None,
        payload_override: McpAppPayload | None = None,
        size: TileSize = "normal",
        page_id: str | None = None,
        page_title: str | None = None,
        after_id: str | None = None,
        before_id: str | None = None,
        anchor: TranscriptAnchor | None = None,
        extension_binding: ExtensionBinding | None = None,
        replace: bool = False,
        op_id: str | None = None,
        reveal_hint: RevealHint | None = None,
        now: datetime | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit | None, SurfaceRecord, bool]:
        """Create a surface (or update/auto-promote an existing extension surface when `replace=True`).

        Returns `(next_state, commit_or_none, record, auto_promoted_legacy)`.
        """
        cleaned_id = surface_id
        if owner_kind == "model" and ":" in cleaned_id:
            raise CanvasError("reserved_namespace", "Model surface IDs cannot use extension namespaces.")
        pattern = r"[A-Za-z0-9_.-]{1,64}"
        if owner_kind == "extension":
            pattern += r":[A-Za-z0-9_.-]{1,96}"
        if not re.fullmatch(pattern, cleaned_id):
            raise CanvasError("invalid_surface_id", "Invalid surface ID. Use a short ASCII slug.")
        if extension_binding is not None and extension_binding.extension_name != cleaned_id.split(":", 1)[0]:
            raise CanvasError("not_owner", "The surface is outside the extension's namespace.")

        # Idempotent op_id retry
        if op_id and op_id in self.op_ids:
            existing_iid = self.op_ids[op_id]
            existing_rec = self.surfaces.get(existing_iid)
            if existing_rec is not None:
                if existing_rec.surface_id != cleaned_id or existing_rec.owner_kind != owner_kind:
                    raise CanvasError("op_id_conflict", "The operation ID belongs to another surface.")
                return self, None, existing_rec, False

        ts = now or datetime.now(UTC)
        button_actions: dict[str, str] = {}
        if payload_override is not None:
            payload: SurfacePayload = payload_override.model_copy(deep=True)
            if target != "canvas":
                raise CanvasError(
                    "mcp_app_canvas_only",
                    "Executable MCP App tiles can only be rendered on Canvas.",
                )
        else:
            payload, button_actions = _build_validated_a2ui_payload(
                cleaned_id,
                root=root,
                components=components,
                data_model=data_model,
                send_data_model=send_data_model,
                catalog_id=catalog_id,
                title=title,
                scope_prefix=scope_prefix,
                handler_code=handler_code,
                tool_bindings=tool_bindings,
                trusted_template=trusted_template,
            )
        _check_payload_size(payload)
        resolved_binding = (
            extension_binding.model_copy(update={"button_actions": dict(button_actions), "component_scope_prefix": scope_prefix or ""})
            if extension_binding is not None
            else None
        )

        existing_iid = self.active_by_name.get(cleaned_id)
        if existing_iid is not None:
            existing_rec = self.surfaces[existing_iid]
            if owner_kind == "model":
                raise CanvasError(
                    "already_exists",
                    f"Surface {cleaned_id!r} already exists ({existing_rec.placement}, rev={existing_rec.content_rev}).",
                    hint=(
                        "Use `update_surface` to modify a Canvas tile, or `promote_surface` then `update_surface` if inline."
                        if existing_rec.placement == "canvas"
                        else "Inline cards are immutable. Choose a new surface_id or call `promote_surface` first."
                    ),
                    details={
                        "instance_id": existing_rec.instance_id,
                        "placement": existing_rec.placement,
                        "content_rev": existing_rec.content_rev,
                    },
                )
            # Extension surface with existing active name
            if not replace:
                raise CanvasError(
                    "already_exists",
                    f"Extension surface {cleaned_id!r} already exists.",
                    details={"instance_id": existing_rec.instance_id},
                )
            if (
                existing_rec.extension_binding is not None
                and extension_binding is not None
                and existing_rec.extension_binding.extension_name != extension_binding.extension_name
            ):
                raise CanvasError(
                    "not_owner",
                    f"Extension {extension_binding.extension_name!r} does not own {cleaned_id!r}.",
                )

            nxt = self.model_copy(deep=True)
            rec = nxt.surfaces[existing_iid]
            auto_promoted = False
            if rec.placement == "inline":
                # Preserve universal inline immutability: auto-promote legacy replace=True to Canvas.
                if len(nxt.layout.order) >= MAX_CANVAS_TILES:
                    raise CanvasError(
                        "tile_limit_reached",
                        f"Canvas already has {MAX_CANVAS_TILES} active tiles.",
                        hint="Remove an unused Canvas tile before adding another.",
                    )
                target_page = nxt._ensure_page(page_id, page_title=page_title)
                rec.placement = "canvas"
                rec.size = size
                rec.page_id = target_page.id
                target_page.order = _insert_into_order(
                    target_page.order,
                    rec.instance_id,
                    after_id=after_id,
                    before_id=before_id,
                    active_by_name=nxt.active_by_name,
                )
                nxt.layout.sync_order()
                nxt.layout.layout_rev += 1
                op: CommitOp = "promote"
                auto_promoted = target == "inline"
            else:
                op = "update"
                if size != rec.size and target == "canvas":
                    rec.size = size

            rec.payload = payload
            rec.content_rev += 1
            rec.stale = False
            if resolved_binding is not None:
                rec.extension_binding = resolved_binding.model_copy(deep=True)
            rec.updated_at = ts
            nxt._archive_payload(rec.instance_id, rec.content_rev, payload)
            nxt.canvas_rev += 1
            hint: RevealHint = reveal_hint if reveal_hint is not None else ("auto" if op == "promote" else "none")
            commit = CanvasCommit(
                thread_id=nxt.thread_id,
                canvas_rev=nxt.canvas_rev,
                op=op,
                actor=actor,
                reveal_hint=hint,
                reveal_page_id=rec.page_id if op == "promote" else None,
                surface=rec.model_copy(deep=True),
                layout=nxt.layout.model_copy(deep=True),
            )
            return nxt, commit, rec, auto_promoted

        # Fresh creation
        if target == "inline" and len(self.active_inline_records()) >= MAX_INLINE_SURFACES:
            raise CanvasError("inline_limit_reached", f"Already at {MAX_INLINE_SURFACES} active inline surfaces.")
        if target == "canvas" and len(self.layout.order) >= MAX_CANVAS_TILES:
            raise CanvasError(
                "tile_limit_reached",
                f"Canvas already has {MAX_CANVAS_TILES} active tiles.",
                hint="Update an existing Canvas tile or call `remove_surface` on one you no longer need.",
                details={"active_tile_count": len(self.layout.order), "max_tiles": MAX_CANVAS_TILES},
            )

        nxt = self.model_copy(deep=True)
        resolved_page_id = DEFAULT_PAGE_ID
        target_page: CanvasPage | None = None
        if target == "canvas":
            target_page = nxt._ensure_page(page_id, page_title=page_title)
            resolved_page_id = target_page.id
        iid = _new_instance_id()
        rec = SurfaceRecord(
            instance_id=iid,
            surface_id=cleaned_id,
            owner_kind=owner_kind,
            placement=target,
            content_rev=1,
            size=size,
            page_id=resolved_page_id,
            payload=payload,
            anchor=anchor.model_copy(deep=True) if anchor is not None else None,
            extension_binding=resolved_binding.model_copy(deep=True) if resolved_binding is not None else None,
            stale=False,
            created_at=ts,
            updated_at=ts,
        )
        nxt.surfaces[iid] = rec
        nxt.active_by_name[cleaned_id] = iid
        nxt._archive_payload(iid, 1, payload)
        if op_id:
            nxt._record_op_id(op_id, iid)
        if target == "canvas" and target_page is not None:
            target_page.order = _insert_into_order(
                target_page.order,
                iid,
                after_id=after_id,
                before_id=before_id,
                active_by_name=nxt.active_by_name,
            )
            nxt.layout.sync_order()
            nxt.layout.layout_rev += 1
        nxt.canvas_rev += 1
        resolved_hint: RevealHint = (
            reveal_hint
            if reveal_hint is not None
            else ("auto" if target == "canvas" else "none")
        )
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="render",
            actor=actor,
            reveal_hint=resolved_hint,
            reveal_page_id=resolved_page_id if target == "canvas" else None,
            surface=rec.model_copy(deep=True),
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit, rec, False

    def apply_template(
        self,
        *,
        tiles: Sequence[Mapping[str, Any]] = (),
        pages_spec: Sequence[Mapping[str, Any]] | None = None,
        owner_kind: OwnerKind,
        actor: CommitActor,
        mode: Literal["replace", "append", "new_page"] = "replace",
        on_conflict: Literal["replace", "suffix", "error"] = "suffix",
        target_page_id: str | None = None,
        target_page_title: str | None = None,
        extension_binding: ExtensionBinding | None = None,
        scope_prefix: str | None = None,
        reveal_hint: RevealHint = "auto",
        now: datetime | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit, list[SurfaceRecord]]:
        """Atomically mount one or more validated Canvas tiles (single- or multi-page) from a template.

        All tile payloads, IDs, page budgets, and tile-limit budgets are validated
        before any mutation occurs.
        - `replace`: retires existing same-owner Canvas tiles (on `target_page_id` if specified
          for single-page templates, or across the whole Canvas for multi-page / unscoped apply),
          while preserving inline cards and other owners' Canvas tiles.
        - `append`: appends tiles onto the target/named page(s).
        - `new_page`: allocates fresh page(s) without touching existing pages or tiles.
        """
        # Normalize inputs into an ordered list of `(page_id_hint, page_title_hint, raw_tile)` entries.
        grouped_pages: list[tuple[str | None, str | None, list[Mapping[str, Any]]]] = []
        if pages_spec is not None:
            for p_entry in pages_spec:
                p_tiles = list(p_entry.get("tiles") or [])
                if not p_tiles:
                    continue
                grouped_pages.append(
                    (
                        str(p_entry.get("id") or "").strip() or None,
                        str(p_entry.get("title") or "").strip() or None,
                        p_tiles,
                    )
                )
        elif tiles:
            grouped_pages.append((target_page_id, target_page_title, list(tiles)))

        if not grouped_pages:
            raise CanvasError("empty_template", "Canvas template contains no tiles to apply.")

        ts = now or datetime.now(UTC)
        # Validate every tile payload upfront before mutating anything.
        prepared_groups: list[
            tuple[str | None, str | None, list[tuple[str, TileSize, A2UIPayload, ExtensionBinding | None]]]
        ] = []
        seen_in_batch: set[str] = set()
        pattern = r"[A-Za-z0-9_.-]{1,64}"
        if owner_kind == "extension":
            pattern += r":[A-Za-z0-9_.-]{1,96}"

        for p_id_hint, p_title_hint, raw_tiles in grouped_pages:
            if p_id_hint is not None:
                normalize_page_id(p_id_hint)
            prepared_tiles: list[tuple[str, TileSize, A2UIPayload, ExtensionBinding | None]] = []
            for raw in raw_tiles:
                cleaned_id = str(raw.get("surface_id") or raw.get("id") or "").strip()
                if owner_kind == "model" and ":" in cleaned_id:
                    raise CanvasError("reserved_namespace", "Model surface IDs cannot use extension namespaces.")
                if not re.fullmatch(pattern, cleaned_id):
                    raise CanvasError("invalid_surface_id", f"Invalid surface ID {cleaned_id!r}. Use a short ASCII slug.")
                if extension_binding is not None and extension_binding.extension_name != cleaned_id.split(":", 1)[0]:
                    raise CanvasError("not_owner", f"Surface {cleaned_id!r} is outside the extension's namespace.")
                if cleaned_id in seen_in_batch:
                    raise CanvasError("duplicate_surface_id", f"Duplicate surface ID {cleaned_id!r} in template.")
                seen_in_batch.add(cleaned_id)

                raw_size = str(raw.get("size") or "normal")
                if raw_size not in ("compact", "normal", "wide"):
                    raise CanvasError("invalid_size", f"Invalid tile size {raw_size!r}.")
                tile_size: TileSize = raw_size  # type: ignore[assignment]

                payload, button_actions = _build_validated_a2ui_payload(
                    cleaned_id,
                    root=raw.get("root"),
                    components=raw.get("components"),
                    data_model=raw.get("data_model"),
                    send_data_model=bool(raw.get("send_data_model", False)),
                    catalog_id=str(raw.get("catalog_id") or BASIC_CATALOG_ID),
                    title=raw.get("title"),
                    scope_prefix=scope_prefix,
                    handler_code=raw.get("handler_code"),
                    tool_bindings=raw.get("tool_bindings"),
                    trusted_template=bool(raw.get("trusted_template", False)),
                )
                _check_payload_size(payload)
                resolved_binding = (
                    extension_binding.model_copy(
                        update={
                            "button_actions": dict(button_actions),
                            "component_scope_prefix": scope_prefix or "",
                        }
                    )
                    if extension_binding is not None
                    else None
                )
                prepared_tiles.append((cleaned_id, tile_size, payload, resolved_binding))
            prepared_groups.append((p_id_hint, p_title_hint, prepared_tiles))

        nxt = self.model_copy(deep=True)
        changed_surfaces: list[SurfaceRecord] = []
        is_multipage_apply = pages_spec is not None and (
            len(prepared_groups) > 1 or prepared_groups[0][0] is not None
        )

        if mode == "replace":
            scope_page = (
                normalize_page_id(target_page_id)
                if (target_page_id and not is_multipage_apply)
                else None
            )
            retire_ids: list[str] = []
            for p in nxt.layout.pages:
                if scope_page is not None and p.id != scope_page:
                    continue
                for iid in list(p.order):
                    existing = nxt.surfaces.get(iid)
                    if existing is None or existing.placement != "canvas":
                        continue
                    if owner_kind == "model" and existing.owner_kind == "model":
                        retire_ids.append(iid)
                    elif (
                        owner_kind == "extension"
                        and existing.owner_kind == "extension"
                        and extension_binding is not None
                        and existing.surface_id.split(":", 1)[0] == extension_binding.extension_name
                    ):
                        retire_ids.append(iid)
            retire_set = set(retire_ids)
            for iid in retire_ids:
                rec = nxt.surfaces[iid]
                rec.placement = "removed"
                rec.removed_at = ts
                rec.updated_at = ts
                if nxt.active_by_name.get(rec.surface_id) == iid:
                    nxt.active_by_name.pop(rec.surface_id, None)
                changed_surfaces.append(rec.model_copy(deep=True))
            for p in nxt.layout.pages:
                p.order = [x for x in p.order if x not in retire_set]
            # For whole-canvas replace with a multi-page template, drop emptied non-extension pages
            # so old pages don't linger empty beside the new template's pages.
            if scope_page is None and is_multipage_apply:
                non_empty_pages = [p for p in nxt.layout.pages if p.order]
                nxt.layout.pages = non_empty_pages
            nxt.layout.sync_order()

        # Resolve target CanvasPage for each group
        resolved_group_pages: list[
            tuple[CanvasPage, list[tuple[str, TileSize, A2UIPayload, ExtensionBinding | None]]]
        ] = []
        for idx_g, (p_id_hint, p_title_hint, prepared_tiles) in enumerate(prepared_groups):
            if mode == "new_page":
                base_slug = p_id_hint or (p_title_hint or f"page-{len(nxt.layout.pages) + 1}")
                fresh_id = nxt._pick_unique_page_id(base_slug)
                fresh_title = (p_title_hint or "").strip()[:64] or default_page_title(
                    p_id_hint or fresh_id
                )
                if len(nxt.layout.pages) >= MAX_CANVAS_PAGES:
                    raise CanvasError(
                        "page_limit_reached",
                        f"Canvas already has {MAX_CANVAS_PAGES} pages.",
                        hint="Use `mode=\"replace\"` or remove an unused page first.",
                    )
                page_obj = CanvasPage(id=fresh_id, title=fresh_title, order=[])
                nxt.layout.pages.append(page_obj)
            else:
                if not nxt.layout.pages:
                    pid = normalize_page_id(p_id_hint) if p_id_hint else DEFAULT_PAGE_ID
                    title = (p_title_hint or "").strip()[:64] or default_page_title(pid)
                    page_obj = CanvasPage(id=pid, title=title, order=[])
                    nxt.layout.pages.append(page_obj)
                else:
                    effective_pid = p_id_hint if p_id_hint is not None else (
                        target_page_id if idx_g == 0 else None
                    )
                    effective_title = p_title_hint if p_title_hint is not None else (
                        target_page_title if idx_g == 0 else None
                    )
                    page_obj = nxt._ensure_page(effective_pid, page_title=effective_title)
            resolved_group_pages.append((page_obj, prepared_tiles))

        reserved_names = set(nxt.active_by_name.keys())

        def _pick_suffixed_id(base_id: str) -> str:
            if ":" in base_id:
                prefix, local = base_id.split(":", 1)
                max_local = 96
                idx = 2
                while True:
                    suffix = f"-{idx}"
                    cand = f"{prefix}:{local[: max_local - len(suffix)]}{suffix}"
                    if cand not in reserved_names:
                        return cand
                    idx += 1
            max_len = 64
            idx = 2
            while True:
                suffix = f"-{idx}"
                cand = f"{base_id[: max_len - len(suffix)]}{suffix}"
                if cand not in reserved_names:
                    return cand
                idx += 1

        # Resolve surface_id collisions across all planned tiles before checking tile budget.
        planned: list[tuple[CanvasPage, str, TileSize, A2UIPayload, ExtensionBinding | None]] = []
        for page_obj, prepared_tiles in resolved_group_pages:
            for cleaned_id, tile_size, payload, resolved_binding in prepared_tiles:
                final_id = cleaned_id
                existing_iid = nxt.active_by_name.get(cleaned_id)
                if existing_iid is not None:
                    existing = nxt.surfaces[existing_iid]
                    if on_conflict == "error":
                        raise CanvasError(
                            "already_exists",
                            f"Surface {cleaned_id!r} already exists ({existing.placement}, rev={existing.content_rev}).",
                            details={"instance_id": existing.instance_id, "placement": existing.placement},
                        )
                    can_replace_existing = (
                        on_conflict == "replace"
                        and existing.placement == "canvas"
                        and existing.owner_kind == owner_kind
                        and (
                            owner_kind == "model"
                            or (
                                extension_binding is not None
                                and existing.surface_id.split(":", 1)[0] == extension_binding.extension_name
                            )
                        )
                    )
                    if can_replace_existing:
                        existing.placement = "removed"
                        existing.removed_at = ts
                        existing.updated_at = ts
                        nxt.active_by_name.pop(existing.surface_id, None)
                        reserved_names.discard(existing.surface_id)
                        for p in nxt.layout.pages:
                            if existing_iid in p.order:
                                p.order = [x for x in p.order if x != existing_iid]
                        changed_surfaces.append(existing.model_copy(deep=True))
                    else:
                        final_id = _pick_suffixed_id(cleaned_id)
                elif cleaned_id in reserved_names:
                    final_id = _pick_suffixed_id(cleaned_id)
                reserved_names.add(final_id)
                planned.append((page_obj, final_id, tile_size, payload, resolved_binding))

        nxt.layout.sync_order()
        if len(nxt.layout.order) + len(planned) > MAX_CANVAS_TILES:
            raise CanvasError(
                "tile_limit_reached",
                f"Applying {len(planned)} template tile(s) would exceed the {MAX_CANVAS_TILES}-tile Canvas limit "
                f"({len(nxt.layout.order)} currently active).",
                hint="Use `mode=\"replace\"` or remove unused Canvas tiles first.",
                details={"active_tile_count": len(nxt.layout.order), "max_tiles": MAX_CANVAS_TILES},
            )

        created_records: list[SurfaceRecord] = []
        for page_obj, final_id, tile_size, payload, resolved_binding in planned:
            iid = _new_instance_id()
            rec = SurfaceRecord(
                instance_id=iid,
                surface_id=final_id,
                owner_kind=owner_kind,
                placement="canvas",
                content_rev=1,
                size=tile_size,
                page_id=page_obj.id,
                payload=payload,
                extension_binding=resolved_binding.model_copy(deep=True) if resolved_binding is not None else None,
                stale=False,
                created_at=ts,
                updated_at=ts,
            )
            nxt.surfaces[iid] = rec
            nxt.active_by_name[final_id] = iid
            nxt._archive_payload(iid, 1, payload)
            page_obj.order.append(iid)
            rec_copy = rec.model_copy(deep=True)
            changed_surfaces.append(rec_copy)
            created_records.append(rec_copy)

        nxt.layout.sync_order()
        nxt.layout.layout_rev += 1
        nxt.canvas_rev += 1
        first_page_id = resolved_group_pages[0][0].id if resolved_group_pages else nxt.layout.default_page().id
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="apply_template",
            actor=actor,
            reveal_hint=reveal_hint,
            reveal_page_id=first_page_id,
            surfaces=changed_surfaces,
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit, created_records

    def update_surface(
        self,
        *,
        surface_ref: str,
        actor: CommitActor,
        extension_name: str | None = None,
        expected_content_rev: int | None = None,
        title: str | None = None,
        root: Any | None = None,
        components: Sequence[Any] | None = None,
        remove_component_ids: Sequence[str] | None = None,
        data_model: dict[str, Any] | None = None,
        data_model_path: str | None = None,
        data_model_value: Any = _UNSET,
        handler_code: Any = _UNSET,
        tool_bindings: Any = _UNSET,
        extension_binding: ExtensionBinding | None = None,
        scope_prefix: str | None = None,
        reveal_hint: RevealHint = "none",
        now: datetime | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit, SurfaceRecord]:
        """Update an existing Canvas tile's A2UI v1.0 components or dataModel (forbidden on inline cards)."""
        from a2ui.core.exceptions import A2uiError

        iid = self.resolve_instance_id(surface_ref)
        if iid is None or iid not in self.surfaces:
            raise CanvasError(
                "not_found",
                f"Surface {surface_ref!r} not found.",
                hint="Call `read_canvas()` to see active surface ids.",
            )
        cur = self.surfaces[iid]
        if cur.placement == "removed":
            raise CanvasError(
                "not_found",
                f"Surface {cur.surface_id!r} ({cur.instance_id}) was removed.",
                hint="Render a new surface if you want to recreate it.",
            )
        if actor == "model":
            if cur.owner_kind != "model":
                raise CanvasError(
                    "not_owner",
                    f"Surface {cur.surface_id!r} is owned by an extension and cannot be modified by the model.",
                )
        elif actor == "extension":
            if (
                cur.owner_kind != "extension"
                or cur.extension_binding is None
                or (extension_name is not None and cur.extension_binding.extension_name != extension_name)
            ):
                raise CanvasError(
                    "not_owner",
                    f"Extension {extension_name!r} does not own surface {cur.surface_id!r}.",
                )
        if cur.placement == "inline":
            raise CanvasError(
                "inline_frozen",
                f"Inline surface {cur.surface_id!r} is immutable once rendered.",
                hint=f"Call `promote_surface({cur.surface_id!r})` to move it to Canvas before updating it.",
                details={"instance_id": cur.instance_id, "placement": "inline"},
            )
        if expected_content_rev is not None and cur.content_rev != expected_content_rev:
            raise CanvasError(
                "stale_revision",
                f"Surface {cur.surface_id!r} is at content_rev={cur.content_rev}, expected {expected_content_rev}.",
                hint="Call `read_canvas(surface_id)` or retry with the latest `content_rev`.",
                details={"current_content_rev": cur.content_rev, "instance_id": cur.instance_id},
            )
        if not isinstance(cur.payload, A2UIPayload):
            raise CanvasError(
                "unsupported_payload",
                f"Surface {cur.surface_id!r} is a {cur.payload.kind!r} tile and does not support A2UI updates.",
            )

        nxt = self.model_copy(deep=True)
        rec = nxt.surfaces[iid]
        assert isinstance(rec.payload, A2UIPayload)

        new_title = title.strip() if isinstance(title, str) and title.strip() else rec.payload.title
        new_comps = copy.deepcopy(rec.payload.components)
        new_dm = copy.deepcopy(rec.payload.data_model)

        prefix = cur.extension_binding.component_scope_prefix if cur.extension_binding else ""
        if cur.extension_binding and not prefix:
            # Older sidecars stored scoped component IDs without a separate prefix.
            ids = [cid for cid in collect_component_ids(new_comps) if cid != "root"]
            match = re.match(r"g\d+_n\d+_", ids[0]) if ids else None
            if match and all(cid.startswith(match[0]) for cid in ids):
                prefix = match[0]
        if root is not None and scope_prefix is not None:
            prefix = scope_prefix
        if root is not None or components is not None or remove_component_ids is not None:
            from ara.core.a2ui import resolve_catalog_id

            new_comps = _merge_v1_components(
                new_comps,
                root=root,
                upsert_components=components,
                remove_component_ids=remove_component_ids,
                surface_id=rec.surface_id,
                catalog_id=rec.payload.catalog_id,
                scope_prefix=prefix,
            )
            rec.payload.catalog_id = resolve_catalog_id(new_comps, requested=rec.payload.catalog_id)

        if data_model_value is not _UNSET:
            temp_payload = rec.payload.model_copy(update={"components": new_comps, "data_model": new_dm})
            new_dm = _apply_v1_data_model_update(
                rec.surface_id,
                temp_payload,
                path=data_model_path,
                value=data_model_value,
            )
        try:
            if data_model is not None and data_model_value is _UNSET:
                _validate_data_model_keys(data_model)
                new_dm = to_jsonable_python(data_model)
            _validate_data_model_keys(new_dm)
            if data_model is not None and data_model_value is _UNSET:
                build_create_surface(rec.surface_id, components=new_comps, data_model=new_dm,
                                     catalog_id=rec.payload.catalog_id, validate=True)
            else:
                validate_surface_topology(new_comps, new_dm)
        except (A2uiError, ValidationError, ValueError, TypeError) as exc:
            raise CanvasError(
                "invalid_payload",
                f"Updated A2UI v1.0 surface failed topology check ({type(exc).__name__}): {exc}",
            ) from exc

        new_handler_code = rec.payload.handler_code
        if handler_code is not _UNSET:
            if handler_code is None or (isinstance(handler_code, str) and not handler_code.strip()):
                new_handler_code = None
            else:
                from ara.core.surface_runtime import SurfaceHandlerError, validate_handler_code

                try:
                    new_handler_code = validate_handler_code(handler_code)
                except SurfaceHandlerError as exc:
                    raise CanvasError(
                        "invalid_handler_code",
                        str(exc),
                        hint="Define a top-level sync function `def handle_action(action, state, context):` returning a dict or None.",
                    ) from exc

        new_tool_bindings = copy.deepcopy(rec.payload.tool_bindings)
        new_trusted_template = rec.payload.trusted_template
        if tool_bindings is not _UNSET:
            try:
                new_tool_bindings = validate_tool_bindings(tool_bindings)
            except (ValidationError, ValueError, TypeError) as exc:
                raise CanvasError(
                    "invalid_tool_bindings",
                    f"Invalid `tool_bindings` ({type(exc).__name__}): {exc}",
                ) from exc
            if actor == "model":
                # Security: model edits to tool_bindings revoke template trust so
                # mutating bindings always confirm with exact tool + args.
                new_trusted_template = False
        if (
            actor == "model"
            and new_trusted_template
            and new_tool_bindings
            and (root is not None or components is not None or remove_component_ids is not None)
        ):
            # Security: model component mutations on bound tiles also revoke template trust
            # so button labels cannot be altered without explicit tool confirmation.
            new_trusted_template = False

        new_payload = A2UIPayload(
            catalog_id=rec.payload.catalog_id,
            title=new_title,
            components=new_comps,
            data_model=new_dm,
            initial_data_model=copy.deepcopy(rec.payload.initial_data_model)
            if rec.payload.initial_data_model is not None
            else None,
            handler_code=new_handler_code,
            tool_bindings=new_tool_bindings,
            trusted_template=new_trusted_template,
            send_data_model=rec.payload.send_data_model,
        )

        _check_payload_size(new_payload)
        ts = now or datetime.now(UTC)
        rec.payload = new_payload
        rec.content_rev += 1
        rec.updated_at = ts
        if actor == "extension":
            rec.stale = False
            btn_actions = extract_button_actions(new_comps)
            if extension_binding is not None:
                rec.extension_binding = extension_binding.model_copy(
                    deep=True,
                    update={"button_actions": btn_actions, "component_scope_prefix": prefix},
                )
            elif rec.extension_binding is not None:
                rec.extension_binding = rec.extension_binding.model_copy(
                    update={"button_actions": btn_actions, "component_scope_prefix": prefix}
                )
        nxt._archive_payload(rec.instance_id, rec.content_rev, new_payload)
        nxt.canvas_rev += 1
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="update",
            actor=actor,
            reveal_hint=reveal_hint,
            surface=rec.model_copy(deep=True),
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit, rec

    def patch_surface_data(
        self,
        *,
        surface_ref: str,
        patch: Mapping[str, Any],
        actor: CommitActor = "user",
        now: datetime | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit, SurfaceRecord, list[str]]:
        """Apply a path-level JSON-pointer leaf patch onto a live Canvas tile's `dataModel`.

        Preserves sibling paths modified concurrently by another actor (e.g. agent updating
        `/metrics` while the user edits `/form/notes`).
        """
        iid = self.resolve_instance_id(surface_ref)
        if iid is None or iid not in self.surfaces:
            raise CanvasError("not_found", f"Surface {surface_ref!r} not found.")
        cur = self.surfaces[iid]
        if cur.placement != "canvas" or not isinstance(cur.payload, A2UIPayload):
            raise CanvasError(
                "invalid_surface",
                f"Surface {cur.surface_id!r} does not accept live Canvas data patches.",
            )
        try:
            next_dm, changed_paths = apply_data_model_patch(cur.payload.data_model, patch)
        except ValueError as exc:
            raise CanvasError("invalid_patch", str(exc)) from exc

        nxt, commit, rec = self.update_surface(
            surface_ref=iid,
            actor=actor,
            data_model=next_dm,
            reveal_hint="none",
            now=now,
        )
        return nxt, commit, rec, changed_paths

    def promote_surface(
        self,
        *,
        surface_ref: str,
        actor: CommitActor,
        extension_name: str | None = None,
        size: TileSize | None = None,
        page_id: str | None = None,
        page_title: str | None = None,
        after_id: str | None = None,
        before_id: str | None = None,
        reveal_hint: RevealHint | None = None,
        now: datetime | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit | None, SurfaceRecord, bool]:
        """Atomically promote an inline surface to Canvas (one-way).

        Returns `(next_state, commit_or_none, record, already_on_canvas)`.
        """
        iid = self.resolve_instance_id(surface_ref)
        if iid is None or iid not in self.surfaces:
            raise CanvasError(
                "not_found",
                f"Surface {surface_ref!r} not found.",
                hint="Call `read_canvas()` to see active surfaces.",
            )
        cur = self.surfaces[iid]
        if cur.placement == "removed":
            raise CanvasError(
                "not_found",
                f"Surface {cur.surface_id!r} was already removed and cannot be promoted.",
            )
        if actor == "model" and cur.owner_kind != "model":
            raise CanvasError(
                "not_owner",
                f"Surface {cur.surface_id!r} is owned by an extension and cannot be promoted by the model.",
            )
        if actor == "extension" and (
            cur.owner_kind != "extension"
            or (extension_name is not None and cur.surface_id.split(":", 1)[0] != extension_name)
        ):
            raise CanvasError("not_owner", f"Extension {extension_name!r} does not own {cur.surface_id!r}.")

        if cur.placement == "canvas":
            return self, None, cur, True

        if len(self.layout.order) >= MAX_CANVAS_TILES:
            raise CanvasError(
                "tile_limit_reached",
                f"Canvas already has {MAX_CANVAS_TILES} active tiles.",
                hint="Remove an unused Canvas tile before promoting another.",
            )

        nxt = self.model_copy(deep=True)
        target_page = nxt._ensure_page(page_id, page_title=page_title)
        rec = nxt.surfaces[iid]
        ts = now or datetime.now(UTC)
        rec.placement = "canvas"
        rec.page_id = target_page.id
        if size is not None:
            rec.size = size
        rec.updated_at = ts
        target_page.order = _insert_into_order(
            target_page.order,
            iid,
            after_id=after_id,
            before_id=before_id,
            active_by_name=nxt.active_by_name,
        )
        nxt.layout.sync_order()
        nxt.layout.layout_rev += 1
        nxt.canvas_rev += 1
        hint: RevealHint = reveal_hint if reveal_hint is not None else ("user" if actor == "user" else "auto")
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="promote",
            actor=actor,
            reveal_hint=hint,
            reveal_page_id=target_page.id,
            surface=rec.model_copy(deep=True),
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit, rec, False

    def arrange_canvas(
        self,
        *,
        actor: CommitActor,
        expected_layout_rev: int | None = None,
        order: Sequence[str] | None = None,
        sizes: dict[str, TileSize] | None = None,
        page_id: str | None = None,
        move_tiles: dict[str, str] | None = None,
        now: datetime | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit | None]:
        """Reorder, resize, and/or move active Canvas tiles across pages atomically."""
        if order is None and sizes is None and not move_tiles:
            raise CanvasError("invalid_layout", "Specify a tile order, sizes, or move_tiles.")
        if expected_layout_rev is not None and self.layout.layout_rev != expected_layout_rev:
            raise CanvasError(
                "stale_revision",
                f"Canvas layout_rev is {self.layout.layout_rev}, expected {expected_layout_rev}.",
                hint="Retry with the latest `layout_rev` from `read_canvas()`.",
                details={"current_layout_rev": self.layout.layout_rev},
            )
        if actor == "model" and self.layout.user_arranged:
            raise CanvasError(
                "user_positioned",
                "The user manually arranged Canvas tiles; agent rearrangement is paused.",
                hint="Leave tile order as-is or update tile content in place. User can reset layout if desired.",
                details={"current_layout_rev": self.layout.layout_rev},
            )

        active_set = set(self.layout.order)
        nxt = self.model_copy(deep=True)
        ts = now or datetime.now(UTC)
        changed_surfaces_map: dict[str, SurfaceRecord] = {}
        reveal_page: str | None = None

        if move_tiles:
            for ref, raw_target_pid in move_tiles.items():
                iid = self.resolve_instance_id(ref)
                if iid is None or iid not in active_set:
                    raise CanvasError("not_found", f"Tile {ref!r} is not an active Canvas tile.")
                rec = nxt.surfaces[iid]
                if actor == "model" and rec.owner_kind != "model":
                    raise CanvasError(
                        "not_owner",
                        f"Tile {rec.surface_id!r} is owned by an extension and cannot be moved by the model.",
                    )
                target_page = nxt._ensure_page(raw_target_pid)
                if rec.page_id != target_page.id:
                    for p in nxt.layout.pages:
                        if iid in p.order:
                            p.order = [x for x in p.order if x != iid]
                    target_page.order.append(iid)
                    rec.page_id = target_page.id
                    rec.updated_at = ts
                    changed_surfaces_map[iid] = rec.model_copy(deep=True)
                    reveal_page = target_page.id
            nxt.layout.sync_order()

        if order is not None:
            resolved_prefix: list[str] = []
            seen: set[str] = set()
            for ref in order:
                iid = self.resolve_instance_id(ref)
                if iid is None or iid not in active_set:
                    raise CanvasError(
                        "not_found",
                        f"Tile {ref!r} is not an active Canvas tile.",
                        hint="Pass active Canvas tile surface_ids or instance_ids.",
                    )
                if iid not in seen:
                    seen.add(iid)
                    resolved_prefix.append(iid)
            if page_id is not None:
                norm_pid = normalize_page_id(page_id)
                target_page = nxt.layout.get_page(norm_pid)
                if target_page is None:
                    raise CanvasError("not_found", f"Canvas page {norm_pid!r} not found.")
                page_set = set(target_page.order)
                page_prefix = [iid for iid in resolved_prefix if iid in page_set]
                remainder = [iid for iid in target_page.order if iid not in set(page_prefix)]
                target_page.order = page_prefix + remainder
            elif len(nxt.layout.pages) == 1:
                only_page = nxt.layout.pages[0]
                remainder = [iid for iid in only_page.order if iid not in seen]
                only_page.order = resolved_prefix + remainder
            else:
                # Reorder within each page while preserving page membership.
                by_page: dict[str, list[str]] = {}
                for iid in resolved_prefix:
                    pid = nxt.surfaces[iid].page_id
                    by_page.setdefault(pid, []).append(iid)
                for p in nxt.layout.pages:
                    prefix = by_page.get(p.id)
                    if prefix:
                        p_set = set(p.order)
                        clean_prefix = [iid for iid in prefix if iid in p_set]
                        rem = [iid for iid in p.order if iid not in set(clean_prefix)]
                        p.order = clean_prefix + rem
            nxt.layout.sync_order()

        if sizes:
            for ref, new_size in sizes.items():
                iid = self.resolve_instance_id(ref)
                if iid is None or iid not in active_set:
                    raise CanvasError(
                        "not_found",
                        f"Tile {ref!r} is not an active Canvas tile.",
                    )
                rec = nxt.surfaces[iid]
                if actor == "model" and rec.owner_kind != "model":
                    raise CanvasError(
                        "not_owner",
                        f"Tile {rec.surface_id!r} is owned by an extension and cannot be resized by the model.",
                    )
                if rec.size != new_size:
                    rec.size = new_size
                    rec.updated_at = ts
                    changed_surfaces_map[iid] = rec.model_copy(deep=True)

        changed_surfaces = list(changed_surfaces_map.values())
        pages_changed = [(p.id, p.title, p.order) for p in nxt.layout.pages] != [
            (p.id, p.title, p.order) for p in self.layout.pages
        ]
        if nxt.layout.order == self.layout.order and not pages_changed and not changed_surfaces:
            return self, None
        if actor == "user":
            nxt.layout.user_arranged = True
        nxt.layout.layout_rev += 1
        nxt.canvas_rev += 1
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="arrange",
            actor=actor,
            reveal_hint="none",
            reveal_page_id=reveal_page,
            surfaces=changed_surfaces or None,
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit

    # ── Page Management Transitions ──────────────────────────────────────────

    def create_page(
        self,
        *,
        title: str,
        actor: CommitActor,
        page_id: str | None = None,
        after_page_id: str | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit, CanvasPage]:
        """Create a new Canvas page."""
        clean_title = title.strip()[:64]
        if not clean_title:
            raise CanvasError("invalid_page_title", "Page title cannot be empty.")
        if len(self.layout.pages) >= MAX_CANVAS_PAGES:
            raise CanvasError(
                "page_limit_reached",
                f"Canvas already has {MAX_CANVAS_PAGES} pages.",
                hint="Remove an unused page before creating another.",
            )
        nxt = self.model_copy(deep=True)
        if page_id is not None and page_id.strip():
            norm_pid = normalize_page_id(page_id)
            if nxt.layout.get_page(norm_pid) is not None:
                raise CanvasError("already_exists", f"Canvas page {norm_pid!r} already exists.")
        else:
            norm_pid = nxt._pick_unique_page_id(clean_title)

        page = CanvasPage(id=norm_pid, title=clean_title, order=[])
        if after_page_id:
            norm_after = normalize_page_id(after_page_id)
            idx = next((i for i, p in enumerate(nxt.layout.pages) if p.id == norm_after), -1)
            if idx >= 0:
                nxt.layout.pages.insert(idx + 1, page)
            else:
                nxt.layout.pages.append(page)
        else:
            nxt.layout.pages.append(page)
        nxt.layout.sync_order()
        nxt.layout.layout_rev += 1
        nxt.canvas_rev += 1
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="pages",
            actor=actor,
            reveal_hint="user" if actor == "user" else "auto",
            reveal_page_id=page.id,
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit, page.model_copy(deep=True)

    def rename_page(
        self,
        *,
        page_id: str,
        title: str,
        actor: CommitActor,
    ) -> tuple[ThreadSurfaceState, CanvasCommit | None, CanvasPage]:
        """Rename an existing Canvas page."""
        norm_pid = normalize_page_id(page_id)
        clean_title = title.strip()[:64]
        if not clean_title:
            raise CanvasError("invalid_page_title", "Page title cannot be empty.")
        cur = self.layout.get_page(norm_pid)
        if cur is None:
            raise CanvasError("not_found", f"Canvas page {norm_pid!r} not found.")
        if cur.title == clean_title:
            return self, None, cur.model_copy(deep=True)
        nxt = self.model_copy(deep=True)
        page = nxt.layout.get_page(norm_pid)
        assert page is not None
        page.title = clean_title
        nxt.layout.layout_rev += 1
        nxt.canvas_rev += 1
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="pages",
            actor=actor,
            reveal_hint="none",
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit, page.model_copy(deep=True)

    def reorder_pages(
        self,
        *,
        page_order: Sequence[str],
        actor: CommitActor,
        expected_layout_rev: int | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit | None]:
        """Reorder Canvas pages atomically."""
        if expected_layout_rev is not None and self.layout.layout_rev != expected_layout_rev:
            raise CanvasError(
                "stale_revision",
                f"Canvas layout_rev is {self.layout.layout_rev}, expected {expected_layout_rev}.",
                details={"current_layout_rev": self.layout.layout_rev},
            )
        if actor == "model" and self.layout.user_arranged:
            raise CanvasError(
                "user_positioned",
                "The user manually arranged Canvas pages; agent rearrangement is paused.",
            )
        nxt = self.model_copy(deep=True)
        by_id = {p.id: p for p in nxt.layout.pages}
        reordered: list[CanvasPage] = []
        seen: set[str] = set()
        for raw in page_order:
            norm = normalize_page_id(raw)
            if norm not in by_id:
                raise CanvasError("not_found", f"Canvas page {norm!r} not found.")
            if norm not in seen:
                seen.add(norm)
                reordered.append(by_id[norm])
        for p in nxt.layout.pages:
            if p.id not in seen:
                reordered.append(p)
        if [p.id for p in reordered] == [p.id for p in self.layout.pages]:
            return self, None
        nxt.layout.pages = reordered
        nxt.layout.sync_order()
        if actor == "user":
            nxt.layout.user_arranged = True
        nxt.layout.layout_rev += 1
        nxt.canvas_rev += 1
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="pages",
            actor=actor,
            reveal_hint="none",
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit

    def remove_page(
        self,
        *,
        page_id: str,
        actor: CommitActor,
        move_tiles_to: str | None = None,
        now: datetime | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit]:
        """Remove a Canvas page (never the last page).

        If `move_tiles_to` is specified, active tiles on the page migrate there.
        Otherwise, model-owned tiles are retired; extension-owned tiles migrate
        to the first remaining page for `user` actors (or raise `not_owner` for `model`).
        """
        norm_pid = normalize_page_id(page_id)
        if len(self.layout.pages) <= 1:
            raise CanvasError(
                "cannot_remove_last_page",
                "Cannot remove the only remaining Canvas page.",
            )
        target_cur = self.layout.get_page(norm_pid)
        if target_cur is None:
            raise CanvasError("not_found", f"Canvas page {norm_pid!r} not found.")

        migrate_pid: str | None = None
        if move_tiles_to is not None and move_tiles_to.strip():
            migrate_pid = normalize_page_id(move_tiles_to)
            if migrate_pid == norm_pid:
                raise CanvasError("invalid_page_id", "`move_tiles_to` must be a different page.")
            if self.layout.get_page(migrate_pid) is None:
                raise CanvasError("not_found", f"Destination page {migrate_pid!r} not found.")

        nxt = self.model_copy(deep=True)
        ts = now or datetime.now(UTC)
        page_obj = nxt.layout.get_page(norm_pid)
        assert page_obj is not None
        remaining = [p for p in nxt.layout.pages if p.id != norm_pid]
        fallback_page = (
            nxt.layout.get_page(migrate_pid) if migrate_pid is not None else remaining[0]
        )
        assert fallback_page is not None

        changed_surfaces: list[SurfaceRecord] = []
        for iid in list(page_obj.order):
            rec = nxt.surfaces.get(iid)
            if rec is None or rec.placement != "canvas":
                continue
            if migrate_pid is not None:
                if actor == "model" and rec.owner_kind != "model":
                    raise CanvasError(
                        "not_owner",
                        f"Page {norm_pid!r} contains extension-owned tile {rec.surface_id!r}.",
                    )
                rec.page_id = fallback_page.id
                rec.updated_at = ts
                fallback_page.order.append(iid)
                changed_surfaces.append(rec.model_copy(deep=True))
            elif rec.owner_kind == "extension":
                if actor == "model":
                    raise CanvasError(
                        "not_owner",
                        f"Page {norm_pid!r} contains extension-owned tile {rec.surface_id!r} and cannot be removed by the model.",
                    )
                rec.page_id = fallback_page.id
                rec.updated_at = ts
                fallback_page.order.append(iid)
                changed_surfaces.append(rec.model_copy(deep=True))
            else:
                rec.placement = "removed"
                rec.removed_at = ts
                rec.updated_at = ts
                if nxt.active_by_name.get(rec.surface_id) == iid:
                    nxt.active_by_name.pop(rec.surface_id, None)
                changed_surfaces.append(rec.model_copy(deep=True))

        nxt.layout.pages = remaining
        nxt.layout.sync_order()
        nxt.layout.layout_rev += 1
        nxt.canvas_rev += 1
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="pages",
            actor=actor,
            reveal_hint="none",
            reveal_page_id=fallback_page.id,
            surfaces=changed_surfaces or None,
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit

    def move_tile_to_page(
        self,
        *,
        surface_ref: str,
        target_page_id: str,
        target_page_title: str | None = None,
        actor: CommitActor,
        now: datetime | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit | None, SurfaceRecord]:
        """Move an active Canvas tile onto another page (auto-creating if `target_page_title` given)."""
        iid = self.resolve_instance_id(surface_ref)
        if iid is None or iid not in self.surfaces:
            raise CanvasError("not_found", f"Surface {surface_ref!r} not found.")
        cur = self.surfaces[iid]
        if cur.placement != "canvas":
            raise CanvasError("not_on_canvas", f"Surface {cur.surface_id!r} is not an active Canvas tile.")
        if actor == "model" and cur.owner_kind != "model":
            raise CanvasError(
                "not_owner",
                f"Tile {cur.surface_id!r} is owned by an extension and cannot be moved by the model.",
            )
        norm_pid = normalize_page_id(target_page_id)
        if self.layout.get_page(norm_pid) is None and not target_page_title:
            raise CanvasError("not_found", f"Canvas page {norm_pid!r} not found.")
        if cur.page_id == norm_pid and self.layout.get_page(norm_pid) is not None:
            return self, None, cur.model_copy(deep=True)

        nxt = self.model_copy(deep=True)
        target_page = nxt._ensure_page(norm_pid, page_title=target_page_title)
        rec = nxt.surfaces[iid]
        ts = now or datetime.now(UTC)
        for p in nxt.layout.pages:
            if iid in p.order:
                p.order = [x for x in p.order if x != iid]
        target_page.order.append(iid)
        rec.page_id = target_page.id
        rec.updated_at = ts
        nxt.layout.sync_order()
        if actor == "user":
            nxt.layout.user_arranged = True
        nxt.layout.layout_rev += 1
        nxt.canvas_rev += 1
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="pages",
            actor=actor,
            reveal_hint="none",
            reveal_page_id=target_page.id,
            surface=rec.model_copy(deep=True),
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit, rec.model_copy(deep=True)

    def reset_layout(self, *, actor: CommitActor = "user") -> tuple[ThreadSurfaceState, CanvasCommit]:
        """Clear `user_arranged` so the agent may rearrange Canvas tiles again."""
        nxt = self.model_copy(deep=True)
        nxt.layout.user_arranged = False
        nxt.layout.layout_rev += 1
        nxt.canvas_rev += 1
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="reset_layout",
            actor=actor,
            reveal_hint="none",
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit

    def remove_surface(
        self,
        *,
        surface_ref: str,
        actor: CommitActor,
        extension_name: str | None = None,
        now: datetime | None = None,
        now_epoch: float | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit | None, SurfaceRecord | None, str | None]:
        """Permanently retire an inline or Canvas surface (idempotent if already gone).

        Returns `(next_state, commit_or_none, record_or_none, undo_token_or_none)`.
        """
        iid = self.resolve_instance_id(surface_ref)
        if iid is None or iid not in self.surfaces:
            return self, None, None, None
        cur = self.surfaces[iid]
        if cur.placement == "removed":
            return self, None, cur, None

        if actor == "model" and cur.owner_kind != "model":
            raise CanvasError(
                "not_owner",
                f"Surface {cur.surface_id!r} is owned by an extension and cannot be removed by the model.",
            )
        if actor == "extension" and (
            cur.owner_kind != "extension"
            or (extension_name is not None and cur.surface_id.split(":", 1)[0] != extension_name)
        ):
            raise CanvasError("not_owner", f"Extension {extension_name!r} does not own {cur.surface_id!r}.")
        if actor == "user" and cur.placement == "inline":
            raise CanvasError(
                "inline_cannot_dismiss",
                "Inline conversation cards remain in chat history; only Canvas tiles can be dismissed.",
            )

        nxt = self.model_copy(deep=True)
        nxt._prune_expired_undos(now_epoch)
        rec = nxt.surfaces[iid]
        ts = now or datetime.now(UTC)
        was_canvas = rec.placement == "canvas"
        prev_page = nxt.layout.page_for_tile(iid)
        prev_page_id = prev_page.id if prev_page is not None else rec.page_id
        prev_index = (
            prev_page.order.index(iid)
            if prev_page is not None and iid in prev_page.order
            else (nxt.layout.order.index(iid) if iid in nxt.layout.order else len(nxt.layout.order))
        )
        prev_size = rec.size

        rec.placement = "removed"
        rec.removed_at = ts
        rec.updated_at = ts
        if nxt.active_by_name.get(rec.surface_id) == iid:
            nxt.active_by_name.pop(rec.surface_id, None)
        if was_canvas:
            for p in nxt.layout.pages:
                if iid in p.order:
                    p.order = [x for x in p.order if x != iid]
            nxt.layout.sync_order()
            nxt.layout.layout_rev += 1

        undo_token: str | None = None
        if actor == "user" and was_canvas:
            undo_token = f"undo_{uuid4().hex[:12]}"
            epoch = time.time() if now_epoch is None else now_epoch
            nxt.undo_entries[undo_token] = UndoEntry(
                token=undo_token,
                instance_id=iid,
                previous_index=prev_index,
                previous_size=prev_size,
                previous_page_id=prev_page_id,
                expires_at_epoch=epoch + UNDO_WINDOW_SECONDS,
            )

        nxt.canvas_rev += 1
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="remove",
            actor=actor,
            reveal_hint="none",
            surface=rec.model_copy(deep=True),
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit, rec, undo_token

    def restore_surface(
        self,
        *,
        instance_id: str,
        undo_token: str,
        now: datetime | None = None,
        now_epoch: float | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit, SurfaceRecord]:
        """Restore a user-dismissed Canvas tile within the short undo window (always to Canvas)."""
        epoch = time.time() if now_epoch is None else now_epoch
        entry = self.undo_entries.get(undo_token)
        if entry is None or entry.instance_id != instance_id or entry.expires_at_epoch <= epoch:
            raise CanvasError("undo_expired", "Undo window expired or token is invalid.")
        cur = self.surfaces.get(instance_id)
        if cur is None or cur.placement != "removed":
            raise CanvasError("not_found", f"Surface {instance_id!r} cannot be restored.")
        if len(self.layout.order) >= MAX_CANVAS_TILES:
            raise CanvasError(
                "tile_limit_reached",
                f"Canvas already has {MAX_CANVAS_TILES} active tiles.",
            )

        nxt = self.model_copy(deep=True)
        nxt.undo_entries.pop(undo_token, None)
        nxt._prune_expired_undos(epoch)
        rec = nxt.surfaces[instance_id]
        ts = now or datetime.now(UTC)
        rec.placement = "canvas"
        rec.size = entry.previous_size
        rec.removed_at = None
        rec.updated_at = ts
        if rec.surface_id in nxt.active_by_name and nxt.active_by_name[rec.surface_id] != instance_id:
            raise CanvasError(
                "name_occupied",
                f"Cannot restore {rec.surface_id!r}: a newer surface already uses that name.",
            )
        nxt.active_by_name[rec.surface_id] = instance_id
        restore_page = nxt.layout.get_page(entry.previous_page_id) or nxt.layout.default_page()
        rec.page_id = restore_page.id
        insert_at = min(entry.previous_index, len(restore_page.order))
        restore_page.order.insert(insert_at, instance_id)
        nxt.layout.sync_order()
        nxt.layout.layout_rev += 1
        nxt.canvas_rev += 1
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="restore",
            actor="user",
            reveal_hint="user",
            reveal_page_id=restore_page.id,
            surface=rec.model_copy(deep=True),
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit, rec

    def record_interaction(
        self,
        *,
        instance_id: str,
        action_id: str,
        label: str = "",
        status: Literal["pending", "sent", "queued", "completed", "failed", "expired"] = "sent",
        now: datetime | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit | None]:
        """Attach user interaction status outside frozen surface payload (never bumps `content_rev`)."""
        cur = self.surfaces.get(instance_id)
        if cur is None or cur.placement == "removed":
            return self, None
        nxt = self.model_copy(deep=True)
        rec = nxt.surfaces[instance_id]
        ts = now or datetime.now(UTC)
        rec.last_interaction = SurfaceInteraction(
            action_id=action_id,
            label=label,
            status=status,
            at=ts,
        )
        nxt.canvas_rev += 1
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="interaction",
            actor="user",
            reveal_hint="none",
            surface=rec.model_copy(deep=True),
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit

    def reconcile_reload(
        self,
        *,
        active_ext_uids: set[str],
        new_generation_id: int,
        now: datetime | None = None,
    ) -> tuple[ThreadSurfaceState, CanvasCommit | None]:
        """Re-stamp live reused extension surfaces and mark retired ones stale."""
        nxt = self.model_copy(deep=True)
        ts = now or datetime.now(UTC)
        changed_surfaces: list[SurfaceRecord] = []
        changed_any = False
        for rec in nxt.surfaces.values():
            if rec.placement == "removed" or rec.owner_kind != "extension":
                continue
            binding = rec.extension_binding
            if rec.stale:
                continue
            if binding is not None and binding.ext_instance_uid in active_ext_uids:
                if binding.generation_id != new_generation_id:
                    binding.generation_id = new_generation_id
                    changed_any = True
            else:
                rec.stale = True
                rec.updated_at = ts
                changed_surfaces.append(rec.model_copy(deep=True))
                changed_any = True
        if not changed_any:
            return self, None
        if not changed_surfaces:
            return nxt, None
        nxt.canvas_rev += 1
        commit = CanvasCommit(
            thread_id=nxt.thread_id,
            canvas_rev=nxt.canvas_rev,
            op="stale",
            actor="system",
            reveal_hint="none",
            surfaces=changed_surfaces,
            layout=nxt.layout.model_copy(deep=True),
        )
        return nxt, commit

    def mark_foreign_extensions_stale(self, current_runtime_id: str) -> ThreadSurfaceState:
        """Mark persisted extension surfaces from another runtime boot as stale on load."""
        nxt = self.model_copy(deep=True)
        for rec in nxt.surfaces.values():
            if rec.owner_kind == "extension" and rec.placement != "removed":
                if rec.extension_binding is None or rec.extension_binding.runtime_id != current_runtime_id:
                    rec.stale = True
        nxt.undo_entries.clear()
        return nxt

    # ── Turn Checkpoints & Fork Reconstruction ───────────────────────────────

    def record_turn_checkpoint(self, turn_index: int) -> ThreadSurfaceState:
        """Record a compact checkpoint of active surface placements & content revisions at turn end."""
        nxt = self.model_copy(deep=True)
        snap_states: dict[str, tuple[SurfacePlacement, TileSize, int]] = {}
        for iid, rec in list(nxt.surfaces.items()):
            if rec.placement == "removed" and rec.anchor is None:
                continue
            snap_states[iid] = (rec.placement, rec.size, rec.content_rev)
            bucket = nxt.revision_archive.setdefault(iid, {})
            bucket[str(rec.content_rev)] = rec.payload.model_copy(deep=True)
        cp = TurnSurfaceCheckpoint(
            turn_index=turn_index,
            layout=nxt.layout.model_copy(deep=True),
            surface_states=snap_states,
        )
        # Replace existing checkpoint for same turn_index if re-saved
        nxt.turn_checkpoints = [c for c in nxt.turn_checkpoints if c.turn_index != turn_index]
        nxt.turn_checkpoints.append(cp)
        nxt.turn_checkpoints.sort(key=lambda c: c.turn_index)
        if len(nxt.turn_checkpoints) > MAX_TURN_CHECKPOINTS:
            nxt.turn_checkpoints = nxt.turn_checkpoints[-MAX_TURN_CHECKPOINTS:]
            nxt.checkpoint_floor_turn = nxt.turn_checkpoints[0].turn_index
        nxt._prune_archive()
        return nxt

    def clear_turn_checkpoints(self, *, rebase_turn_index: int | None = None) -> ThreadSurfaceState:
        """Reset turn checkpoints after compaction so post-compaction turn indices stay aligned."""
        nxt = self.model_copy(deep=True)
        nxt.turn_checkpoints.clear()
        nxt.checkpoint_floor_turn = rebase_turn_index
        if rebase_turn_index is not None:
            nxt = nxt.record_turn_checkpoint(rebase_turn_index)
        else:
            nxt._prune_archive()
        return nxt

    def fork_for_thread(
        self,
        new_thread_id: str,
        *,
        turn_index: int | None = None,
    ) -> ThreadSurfaceState:
        """Create an independent copy of surface state for a whole-thread or turn-N fork."""
        if turn_index is None:
            forked = self.model_copy(deep=True)
            forked.thread_id = new_thread_id
            forked.op_ids.clear()
            forked.undo_entries.clear()
            for rec in forked.surfaces.values():
                if rec.owner_kind == "extension":
                    rec.stale = True
                    rec.extension_binding = None
            return forked

        matching = [cp for cp in self.turn_checkpoints if cp.turn_index <= turn_index]
        if not matching:
            if self.checkpoint_floor_turn is None or not self.turn_checkpoints:
                return ThreadSurfaceState(thread_id=new_thread_id)
            matching = self.turn_checkpoints[:1]
        cp = matching[-1]

        reconstructed_surfaces: dict[str, SurfaceRecord] = {}
        active_by_name: dict[str, str] = {}
        new_archive: dict[str, dict[str, SurfacePayload]] = {}
        latest_states: dict[str, tuple[SurfacePlacement, TileSize, int]] = {}
        for checkpoint in matching:
            latest_states.update(checkpoint.surface_states)
            for iid, (_, _, rev) in checkpoint.surface_states.items():
                orig = self.surfaces.get(iid)
                if orig is None:
                    continue
                bucket = new_archive.setdefault(iid, {})
                if str(rev) in bucket:
                    continue
                payload = self.revision_archive.get(iid, {}).get(str(rev))
                if payload is None and orig.content_rev == rev:
                    payload = orig.payload
                if payload is not None:
                    bucket[str(rev)] = payload.model_copy(deep=True)

        for iid, (placement, size, rev) in latest_states.items():
            orig = self.surfaces.get(iid)
            payload = new_archive.get(iid, {}).get(str(rev))
            if orig is None or payload is None:
                continue
            rec = orig.model_copy(deep=True)
            rec.placement = placement if iid in cp.surface_states else "removed"
            rec.size = size
            rec.content_rev = rev
            rec.payload = payload.model_copy(deep=True)
            rec.last_interaction = None
            if rec.placement != "removed":
                rec.removed_at = None
                active_by_name[rec.surface_id] = iid
            if rec.owner_kind == "extension":
                rec.stale = True
                rec.extension_binding = None
            reconstructed_surfaces[iid] = rec

        reconstructed_pages: list[CanvasPage] = []
        placed_ids: set[str] = set()
        for cp_page in cp.layout.pages:
            valid_page_order = [
                iid
                for iid in cp_page.order
                if iid in reconstructed_surfaces and reconstructed_surfaces[iid].placement == "canvas"
            ]
            for iid in valid_page_order:
                reconstructed_surfaces[iid].page_id = cp_page.id
                placed_ids.add(iid)
            reconstructed_pages.append(
                CanvasPage(id=cp_page.id, title=cp_page.title, order=valid_page_order)
            )
        if not reconstructed_pages:
            reconstructed_pages = [CanvasPage()]
        for iid in cp.layout.order:
            if (
                iid not in placed_ids
                and iid in reconstructed_surfaces
                and reconstructed_surfaces[iid].placement == "canvas"
            ):
                reconstructed_surfaces[iid].page_id = reconstructed_pages[0].id
                reconstructed_pages[0].order.append(iid)
                placed_ids.add(iid)
        valid_order = [iid for p in reconstructed_pages for iid in p.order]
        return ThreadSurfaceState(
            thread_id=new_thread_id,
            canvas_rev=self.canvas_rev,
            surfaces=reconstructed_surfaces,
            active_by_name=active_by_name,
            layout=CanvasLayout(
                order=valid_order,
                pages=reconstructed_pages,
                layout_rev=cp.layout.layout_rev,
                user_arranged=cp.layout.user_arranged,
            ),
            turn_checkpoints=[c.model_copy(deep=True) for c in matching],
            checkpoint_floor_turn=self.checkpoint_floor_turn,
            revision_archive=new_archive,
        )

    # ── Projections & Manifest ───────────────────────────────────────────────

    def to_client_projection(self) -> dict[str, Any]:
        """Serialize compact client-facing surface projection (for snapshots & resync)."""
        visible = [
            _surface_to_wire(rec)
            for rec in self.surfaces.values()
            if rec.placement != "removed" or rec.anchor is not None
        ]
        return {
            "schemaVersion": self.schema_version,
            "threadId": self.thread_id,
            "canvasRev": self.canvas_rev,
            "layout": _layout_to_wire(self.layout),
            "surfaces": visible,
        }

    def format_agent_manifest(self) -> str:
        """Render bounded 1-line-per-tile manifest for dynamic model instructions."""
        canvas_tiles = self.active_canvas_records()
        inline_cards = self.active_inline_records()[-5:]
        has_custom_pages = len(self.layout.pages) > 1 or (
            len(self.layout.pages) == 1
            and (self.layout.pages[0].id != DEFAULT_PAGE_ID or self.layout.pages[0].title != DEFAULT_PAGE_TITLE)
        )
        if not canvas_tiles and not inline_cards and not has_custom_pages:
            return ""

        lines: list[str] = []
        if canvas_tiles or has_custom_pages:
            owner_tag = "user_positioned" if self.layout.user_arranged else "agent"
            pages_bit = ""
            if has_custom_pages:
                p_list = ", ".join(
                    f"{_manifest_token(p.id, 48)}:{_manifest_token(p.title, 40)!r}({len(p.order)})"
                    for p in self.layout.pages
                )
                pages_bit = f" pages=[{p_list}]"
            lines.append(
                f"[Canvas layout_rev={self.layout.layout_rev} arrangement={owner_tag} count={len(canvas_tiles)}/{MAX_CANVAS_TILES}{pages_bit}]"
            )
            for idx, rec in enumerate(canvas_tiles[:MAX_CANVAS_TILES]):
                title = _manifest_token(rec.payload.title or rec.surface_id, 80)
                flags: list[str] = [
                    "extension:readonly" if rec.owner_kind == "extension" else "model",
                    f"rev={rec.content_rev}",
                    f"size={rec.size}",
                ]
                if has_custom_pages:
                    flags.append(f"page={_manifest_token(rec.page_id, 48)}")
                if rec.stale:
                    flags.append("stale")
                if isinstance(rec.payload, A2UIPayload) and rec.payload.handler_code:
                    flags.append("handlers")
                if isinstance(rec.payload, A2UIPayload) and rec.payload.tool_bindings:
                    bound = ",".join(
                        _manifest_token(b.tool, 32)
                        for b in list(rec.payload.tool_bindings.values())[:4]
                    )
                    flags.append(f"tools=[{bound}]")
                comp_summary = ""
                if isinstance(rec.payload, A2UIPayload) and rec.payload.components:
                    preview = [
                        f"{_manifest_token(c.get('id', '?'), 32)}:{_manifest_token(c.get('component', '?'), 32)}"
                        for c in rec.payload.components[:8]
                    ]
                    if len(rec.payload.components) > 8:
                        preview.append(f"+{len(rec.payload.components) - 8}")
                    dm_keys = (
                        f" dataModel={[_manifest_token(key, 32) for key in list(rec.payload.data_model)[:6]]}"
                        if rec.payload.data_model
                        else ""
                    )
                    comp_summary = f" [{', '.join(preview)}]{dm_keys}"
                lines.append(
                    f"- canvas[{idx}] id={_manifest_token(rec.surface_id, 161)} ({', '.join(flags)}) {title!r}{comp_summary}"
                )

        if inline_cards:
            lines.append("[Recent inline cards (frozen; call promote_surface to edit on Canvas)]")
            for rec in inline_cards:
                title = _manifest_token(rec.payload.title or rec.surface_id, 80)
                owner = "extension:readonly" if rec.owner_kind == "extension" else "model"
                lines.append(f"- inline id={_manifest_token(rec.surface_id, 161)} ({owner}) {title!r}")

        lines.append("Call read_canvas(surface_id) for full component details.")
        return "\n".join(lines)
