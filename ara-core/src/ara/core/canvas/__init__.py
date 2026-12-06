"""Server-owned Dynamic Canvas domain model and state machine.

100% UI-framework-free (only stdlib + Pydantic). Both `ara-web` and `ara-tui`
render projections committed here via `CUSTOM("ara.canvas.commit")` events and
thread snapshot hydration.

Package layout (everything stays importable from `ara.core.canvas`):

- `models`          — limits, typed records, pages/layout, `CanvasCommit`, `CanvasError`
- `payloads`        — A2UI payload validation, component/dataModel merging, ordering helpers
- `state`           — `ThreadSurfaceState` (lookups + bound transitions)
- `surfaces`        — render / update / patch-data transitions
- `layout`          — promote / arrange / page CRUD / tile moves / reset
- `templates_apply` — Canvas Template application
- `lifecycle`       — remove/restore, interactions, reload reconcile, checkpoints, fork, manifest
"""

from __future__ import annotations

from ara.core.protocol import CANVAS_COMMIT_EVENT_NAME
from ara.core.canvas.models import (
    _UNSET as _UNSET,
    DEFAULT_PAGE_ID,
    DEFAULT_PAGE_TITLE,
    MAX_CANVAS_PAGES,
    MAX_CANVAS_TILES,
    MAX_INLINE_SURFACES,
    MAX_OP_IDS,
    MAX_SURFACE_PAYLOAD_BYTES,
    MAX_TURN_CHECKPOINTS,
    PAGE_ID_RE,
    UNDO_WINDOW_SECONDS,
    A2UIPayload,
    CanvasCommit,
    CanvasError,
    CanvasLayout,
    CanvasPage,
    CommitActor,
    CommitOp,
    default_page_title,
    ExtensionBinding,
    McpAppPayload,
    normalize_page_id,
    OwnerKind,
    RevealHint,
    slugify_page_title,
    SurfaceInteraction,
    SurfacePayload,
    SurfacePlacement,
    SurfaceRecord,
    TileSize,
    TranscriptAnchor,
    TurnSurfaceCheckpoint,
    UndoEntry,
)
from ara.core.canvas.payloads import (
    _apply_v1_data_model_update,
    _build_validated_a2ui_payload,
    _check_payload_size as _check_payload_size,
    _merge_v1_components,
    _validate_data_model_keys as _validate_data_model_keys,
    collect_component_ids,
)
from ara.core.canvas.state import (
    ThreadSurfaceState,
)

__all__ = [
    "CANVAS_COMMIT_EVENT_NAME",
    "DEFAULT_PAGE_ID",
    "DEFAULT_PAGE_TITLE",
    "MAX_CANVAS_PAGES",
    "MAX_CANVAS_TILES",
    "MAX_INLINE_SURFACES",
    "MAX_OP_IDS",
    "MAX_SURFACE_PAYLOAD_BYTES",
    "MAX_TURN_CHECKPOINTS",
    "PAGE_ID_RE",
    "UNDO_WINDOW_SECONDS",
    "A2UIPayload",
    "CanvasCommit",
    "CanvasError",
    "CanvasLayout",
    "CanvasPage",
    "CommitActor",
    "CommitOp",
    "default_page_title",
    "ExtensionBinding",
    "McpAppPayload",
    "normalize_page_id",
    "OwnerKind",
    "RevealHint",
    "slugify_page_title",
    "SurfaceInteraction",
    "SurfacePayload",
    "SurfacePlacement",
    "SurfaceRecord",
    "TileSize",
    "TranscriptAnchor",
    "TurnSurfaceCheckpoint",
    "UndoEntry",
    "_apply_v1_data_model_update",
    "_build_validated_a2ui_payload",
    "_merge_v1_components",
    "collect_component_ids",
    "ThreadSurfaceState",
]
