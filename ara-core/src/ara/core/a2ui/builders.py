"""Official A2UI v1.0 authoring builders, renderer actions, and status chips.

`ui.*` lazily proxies the official `a2ui.builder.v1_0` Basic Catalog builders, and the
`build_*` helpers produce canonical, validated `createSurface` / `updateComponents` /
`updateDataModel` / `deleteSurface` message dicts.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import datetime, UTC
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_core import to_jsonable_python
lazy from a2ui.builder import v1_0 as _a2ui_builder
lazy from a2ui.builder.core.base_node import ComponentBuilderNode
lazy from a2ui.core.schema.v1_0 import (
    CreateSurface,
    CreateSurfaceMessage,
    DeleteSurface,
    DeleteSurfaceMessage,
    UpdateComponents,
    UpdateComponentsMessage,
    UpdateDataModel,
    UpdateDataModelMessage,
)

from ara.core.a2ui.client_catalog import current_client_ui_capabilities
from ara.core.a2ui.validation import (
    _assert_canonical_components,
    validate_a2ui_messages,
    validate_surface_topology,
)
from ara.core.a2ui_catalog import resolve_catalog_id
from ara.core.protocol import A2UI_PROTOCOL_VERSION, ARA_CATALOG_ID, BASIC_CATALOG_ID

if TYPE_CHECKING:
    from a2ui.builder.core.base_node import ComponentBuilderNode as _ComponentBuilderNode


StatusTone = Literal["muted", "info", "accent", "success", "warning", "error"]


class StatusChip(BaseModel):
    """Interface-agnostic status badge emitted by `ara-core` extensions over AG-UI."""

    id: str
    label: str
    tone: StatusTone = "muted"


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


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


A2UIUserAction = ActionEvent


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


def normalize_components(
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
    flat = normalize_components(root=root, components=components)
    if flat and catalog_id == ARA_CATALOG_ID:
        # Legacy Ara templates stored visual components without @catalogId.
        # Only qualify names supplied by this renderer. Preserve explicit IDs.
        client = current_client_ui_capabilities()
        if client and client.negotiated:
            for component in flat:
                name = component.get("component")
                if isinstance(name, str) and (owner := client.negotiated.inline_owner(name)):
                    component.setdefault("@catalogId", owner.catalog_id)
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
    flat = normalize_components(root=root, components=components)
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
