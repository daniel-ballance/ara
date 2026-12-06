"""Bounded template documents and offline JSON Schema validation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ara.core.a2ui import BASIC_CATALOG_ID
from ara.core.canvas import (
    A2UIPayload, build_validated_a2ui_payload, check_payload_size, validate_data_model_keys,
)
from ara.core.template_library.spec import CanvasTemplateError

if TYPE_CHECKING:
    from ara.core.template_library.spec import CanvasTemplateSpec


def validate_json_schema(schema: dict[str, Any], *, label: str) -> None:
    from jsonschema import Draft202012Validator, SchemaError

    validate_data_model_keys(schema)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"Invalid {label}: {exc.message}") from exc


def validate_against_json_schema(value: Any, schema: dict[str, Any], *, label: str) -> None:
    from jsonschema import Draft202012Validator, ValidationError
    from referencing import Registry
    from referencing.exceptions import Unresolvable

    try:
        Draft202012Validator(schema, registry=Registry()).validate(value)
    except ValidationError as exc:
        path = "/".join(str(part) for part in exc.absolute_path)
        location = f" at '/{path}'" if path else ""
        raise CanvasTemplateError("invalid_inputs", f"{label} failed schema validation{location}: {exc.message}") from exc
    except (Unresolvable, RecursionError) as exc:
        raise CanvasTemplateError("invalid_inputs", f"{label} has an unresolved or recursive schema reference.") from exc


def schema_satisfied_by(value: Any, schema: dict[str, Any]) -> bool:
    try:
        validate_against_json_schema(value, schema, label="Template inputs")
    except CanvasTemplateError:
        return False
    return True


def validate_template_inputs(value: dict[str, Any]) -> None:
    try:
        validate_data_model_keys(value)
    except (ValueError, TypeError, RecursionError) as exc:
        raise CanvasTemplateError("invalid_inputs", str(exc)) from exc


def validate_canvas_template_spec(spec: CanvasTemplateSpec) -> list[A2UIPayload]:
    """Validate every tile's A2UI v1.0 components, data model, size budget, and `handler_code`."""
    payloads: list[A2UIPayload] = []
    for tile in spec.all_tiles():
        payload, _actions = build_validated_a2ui_payload(
            tile.id,
            components=tile.components,
            data_model=tile.data_model,
            send_data_model=tile.send_data_model,
            catalog_id=tile.catalog_id or BASIC_CATALOG_ID,
            title=tile.title,
            handler_code=tile.handler_code,
            tool_bindings=tile.tool_bindings,
            recipe_binding=tile.recipe_binding,
        )
        check_payload_size(payload)
        payloads.append(payload)
    return payloads


