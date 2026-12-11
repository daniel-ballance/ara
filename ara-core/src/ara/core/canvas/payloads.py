"""Canvas A2UI payload validation, v1.0 component/dataModel merging, and wire projections."""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping, Sequence
from typing import Any
from unicodedata import category
from uuid import uuid4

from pydantic import ValidationError
from pydantic_core import to_json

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
from ara.core.canvas.models import (
    MAX_SURFACE_PAYLOAD_BYTES,
    A2UIPayload,
    CanvasError,
    SurfacePayload,
)
from ara.core.canvas.binding_spec import validate_tool_bindings
from ara.core.canvas.pointers import FORBIDDEN_DATA_MODEL_KEYS
from ara.core.recipes.spec import RecipeTileBinding


def validate_data_model_keys(value: Any) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key in FORBIDDEN_DATA_MODEL_KEYS:
                raise ValueError(f"Forbidden dataModel key {key!r}")
            validate_data_model_keys(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            validate_data_model_keys(child)


def build_validated_a2ui_payload(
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
    recipe_binding: Mapping[str, Any] | RecipeTileBinding | None = None,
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

    validated_recipe_binding: RecipeTileBinding | None = None
    if recipe_binding is not None:
        try:
            validated_recipe_binding = (
                recipe_binding
                if isinstance(recipe_binding, RecipeTileBinding)
                else RecipeTileBinding.model_validate(dict(recipe_binding))
            )
        except (ValidationError, ValueError, TypeError) as exc:
            raise CanvasError(
                "invalid_recipe_binding",
                f"Invalid `recipe_binding` ({type(exc).__name__}): {exc}",
            ) from exc

    try:
        validate_data_model_keys(data_model)
        create_op = build_create_surface(
            surface_id,
            root=root,
            components=components,
            data_model=data_model,
            send_data_model=send_data_model,
            catalog_id=catalog_id,
            validate=True,
        )
        validate_data_model_keys(create_op["createSurface"].get("dataModel"))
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
        recipe_binding=validated_recipe_binding,
        trusted_template=bool(trusted_template),
        send_data_model=bool(cs.get("sendDataModel", False)),
    )
    return payload, button_actions


def apply_v1_data_model_update(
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
        validate_data_model_keys(value)
        if path and any(part in FORBIDDEN_DATA_MODEL_KEYS for part in path.split("/")):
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
        validate_data_model_keys(next_dm)
        validate_surface_topology(existing.components, next_dm)
        return next_dm
    except (A2uiError, ValidationError, ValueError, TypeError) as exc:
        raise CanvasError(
            "invalid_payload",
            f"Invalid A2UI v1.0 dataModel update ({type(exc).__name__}): {exc}",
        ) from exc


def merge_v1_components(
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
    from ara.core.a2ui import normalize_components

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
            flat = normalize_components(root=root, components=upsert_components)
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

    try:
        resolved_catalog_id = resolve_catalog_id(merged, requested=catalog_id)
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


def check_payload_size(payload: SurfacePayload) -> None:
    raw = to_json(payload.model_dump(mode="json", by_alias=True, exclude_none=True))
    if len(raw) > MAX_SURFACE_PAYLOAD_BYTES:
        raise CanvasError(
            "payload_too_large",
            f"Surface payload ({len(raw)} bytes) exceeds maximum ({MAX_SURFACE_PAYLOAD_BYTES} bytes).",
            hint="Reduce component count or truncate verbose text/table rows.",
        )


def collect_component_ids(components: Sequence[dict[str, Any]]) -> list[str]:
    return [component["id"] for component in components if isinstance(component.get("id"), str)]


def manifest_token(value: Any, limit: int) -> str:
    text = re.sub(r"[\r\n\t]+", " ", str(value))
    escaped = "".join(ascii(ch)[1:-1] if category(ch)[0] == "C" or category(ch) in {"Zl", "Zp"} else ch for ch in text)
    return escaped[:limit]


def new_instance_id() -> str:
    return f"sf_{uuid4().hex[:16]}"


def insert_into_order(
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
