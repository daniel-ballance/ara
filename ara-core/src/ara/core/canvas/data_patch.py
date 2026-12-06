"""Validation for client-submitted Canvas data patches."""

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic_core import to_json, to_jsonable_python

from ara.core.canvas.pointers import apply_pointer_patch, validate_json_pointer

MAX_PATCH_KEYS = 64
MAX_PATCH_PAYLOAD_BYTES = 32 * 1024


def apply_data_model_patch(
    data_model: Mapping[str, Any], patch: Mapping[str, Any], deletes: Sequence[str] = (),
) -> tuple[dict[str, Any], list[str]]:
    """Validate a bounded user draft patch with independent assignments and deletes."""
    if not isinstance(patch, Mapping) or not (patch or deletes):
        raise ValueError("At least one dataModel assignment or deletion is required.")
    if len(patch) + len(deletes) > MAX_PATCH_KEYS:
        raise ValueError(f"Canvas data patch exceeds maximum of {MAX_PATCH_KEYS} paths.")
    assigns = {validate_json_pointer(path): to_jsonable_python(value) for path, value in patch.items()}
    removals = [validate_json_pointer(path) for path in deletes]
    if len(to_json([assigns, removals])) > MAX_PATCH_PAYLOAD_BYTES:
        raise ValueError(f"Canvas data patch exceeds {MAX_PATCH_PAYLOAD_BYTES} bytes.")
    return apply_pointer_patch(data_model, assigns, removals), [*assigns, *removals]
