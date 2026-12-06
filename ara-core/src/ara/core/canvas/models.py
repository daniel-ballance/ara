"""Dynamic Canvas domain model: limits, typed records, layout/pages, commits, and errors.

Pure Pydantic data (no transitions). `ThreadSurfaceState` in `ara.core.canvas.state`
owns these records; transitions live in `surfaces`, `layout`, `templates_apply`, `lifecycle`.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ara.core.a2ui import BASIC_CATALOG_ID
from ara.core.canvas.binding_spec import ToolBinding
from ara.core.recipes.spec import RecipeTileBinding


UNSET: Any = object()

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

TileSize = Literal["compact", "normal", "wide"]

OwnerKind = Literal["model", "extension", "module"]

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
    recipe_binding: RecipeTileBinding | None = Field(default=None, alias="recipeBinding")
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
    frozen: bool = Field(default=False, exclude_if=lambda value: not value)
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
            "layout": layout_to_wire(self.layout),
        }
        if self.reveal_page_id is not None:
            out["revealPageId"] = self.reveal_page_id
        if self.surface is not None:
            out["surface"] = surface_to_wire(self.surface)
        if self.surfaces is not None:
            out["surfaces"] = [surface_to_wire(s) for s in self.surfaces]
        return out


def layout_to_wire(layout: CanvasLayout) -> dict[str, Any]:
    return {
        "order": list(layout.order),
        "pages": [
            {"id": p.id, "title": p.title, "order": list(p.order)}
            for p in layout.pages
        ],
        "layoutRev": layout.layout_rev,
        "userArranged": layout.user_arranged,
    }


def surface_to_wire(rec: SurfaceRecord) -> dict[str, Any]:
    removed_a2ui = rec.placement == "removed" and isinstance(rec.payload, A2UIPayload)
    exclude_fields: set[str] | None = None
    if isinstance(rec.payload, A2UIPayload):
        exclude_fields = {"handler_code"}
        if removed_a2ui:
            exclude_fields |= {"components", "data_model", "initial_data_model", "tool_bindings", "recipe_binding", "trusted_template"}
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
