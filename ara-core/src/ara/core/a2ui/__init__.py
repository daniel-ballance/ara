"""Official Google A2UI v1.0 protocol primitives for `ara-core` and status chips.

Zero UI-framework imports. Capabilities, tools, and extensions construct and
validate canonical A2UI v1.0 (`https://a2ui.org/specification/v1.0-a2ui/`)
messages backed by `a2ui-core` and `a2ui-agent-sdk` (Basic Catalog v1.0),
carried over AG-UI 1.0 `ActivitySnapshotEvent`s with
`activity_type="a2ui-surface"` and `content={"a2ui_operations": [...]}`.

Package layout (everything stays importable from `ara.core.a2ui`):

- `builders`          — `ui.*` authoring namespace, `build_*` message builders, `ActionEvent`, `StatusChip`
- `validation`        — catalog/topology validation, component-ID scoping, op introspection
- `events`            — `A2UIOperationsEvent`, `CanvasCommitEvent`, `JournaledCustomEvent`
- `canvas_capability` — per-run Dynamic Canvas `CanvasCapability` + `CanvasToolBackend` + tool results
- `instructions`      — shared model-facing A2UI design & catalog rules
- `legacy`            — quarantined pre-Canvas `A2UICapability`, `ThreadSurfaceStore`, `emit_*`
"""

from __future__ import annotations

from ara.core.a2ui.builders import (
    A2UIUserAction,
    ActionEvent,
    StatusChip,
    StatusTone,
    build_create_surface,
    build_delete_surface,
    build_update_components,
    build_update_data_model,
    flatten_root,
    normalize_components,
    ui,
)
from ara.core.a2ui.canvas_capability import (
    _CANVAS_INSTRUCTIONS as _CANVAS_INSTRUCTIONS,
    CanvasCapability,
    CanvasPageToolResult,
    CanvasReadResult,
    CanvasTemplateApplyResult,
    CanvasTemplateDescribeResult,
    CanvasTemplateSaveResult,
    CanvasTemplateSearchResult,
    CanvasToolBackend,
    CanvasToolResult,
    QueryRecipeRunResult,
    SurfaceActionTestResult,
    SurfaceToolResult,
)
from ara.core.a2ui.client_catalog import (
    ClientCapabilityRegistry,
    ClientComponentSpec,
    ClientKind,
    ClientUICapabilities,
    ComponentFidelity,
    active_client_ui_capabilities,
    current_client_ui_capabilities,
    format_client_ui_manifest,
)
from ara.core.a2ui.events import A2UIOperationsEvent, CanvasCommitEvent, JournaledCustomEvent
from ara.core.a2ui.legacy import (
    _A2UI_INSTRUCTIONS as _A2UI_INSTRUCTIONS,
    A2UICapability,
    StatusChipsEvent,
    ThreadSurfaceStore,
    active_surface_store,
    emit_create_surface,
    emit_delete_surface,
    emit_status_chips,
    emit_update_components,
    emit_update_data_model,
)
from ara.core.a2ui.validation import (
    extract_button_actions,
    extract_surface_summary,
    get_basic_catalog,
    scope_component_ids,
    validate_a2ui_messages,
    validate_surface_topology,
)
from ara.core.a2ui_catalog import (
    ARA_CATALOG_ID,
    UIComponentDescribeResult,
    UIComponentSearchResult,
    describe_ui_components,
    get_ara_catalog,
    get_supported_catalogs,
    resolve_catalog_id,
    search_ui_components,
)
from ara.core.protocol import (
    A2UI_ACTIVITY_TYPE,
    A2UI_OPERATIONS_KEY,
    A2UI_PROTOCOL_VERSION,
    BASIC_CATALOG_ID,
    MAX_SURFACE_DEPTH,
    MAX_SURFACE_NODES,
    STATUS_ACTIVITY_TYPE,
    STATUS_MESSAGE_ID,
)

# Backwards-compatible private alias (pre-split callers import `_normalize_components`).
_normalize_components = normalize_components

__all__ = [
    "A2UI_ACTIVITY_TYPE",
    "A2UI_OPERATIONS_KEY",
    "A2UI_PROTOCOL_VERSION",
    "ARA_CATALOG_ID",
    "BASIC_CATALOG_ID",
    "MAX_SURFACE_DEPTH",
    "MAX_SURFACE_NODES",
    "STATUS_ACTIVITY_TYPE",
    "STATUS_MESSAGE_ID",
    "A2UICapability",
    "A2UIOperationsEvent",
    "A2UIUserAction",
    "ActionEvent",
    "CanvasCapability",
    "CanvasCommitEvent",
    "CanvasPageToolResult",
    "CanvasReadResult",
    "CanvasTemplateApplyResult",
    "CanvasTemplateDescribeResult",
    "CanvasTemplateSaveResult",
    "CanvasTemplateSearchResult",
    "CanvasToolBackend",
    "CanvasToolResult",
    "ClientCapabilityRegistry",
    "ClientComponentSpec",
    "ClientKind",
    "ClientUICapabilities",
    "ComponentFidelity",
    "JournaledCustomEvent",
    "QueryRecipeRunResult",
    "StatusChip",
    "StatusChipsEvent",
    "StatusTone",
    "SurfaceActionTestResult",
    "SurfaceToolResult",
    "ThreadSurfaceStore",
    "UIComponentDescribeResult",
    "UIComponentSearchResult",
    "active_client_ui_capabilities",
    "active_surface_store",
    "build_create_surface",
    "build_delete_surface",
    "build_update_components",
    "build_update_data_model",
    "current_client_ui_capabilities",
    "describe_ui_components",
    "emit_create_surface",
    "emit_delete_surface",
    "emit_status_chips",
    "emit_update_components",
    "emit_update_data_model",
    "extract_button_actions",
    "extract_surface_summary",
    "flatten_root",
    "format_client_ui_manifest",
    "get_ara_catalog",
    "get_basic_catalog",
    "get_supported_catalogs",
    "normalize_components",
    "resolve_catalog_id",
    "scope_component_ids",
    "search_ui_components",
    "ui",
    "validate_a2ui_messages",
    "validate_surface_topology",
]
