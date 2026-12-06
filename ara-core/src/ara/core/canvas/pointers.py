"""JSON Pointer operations on Canvas documents."""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping, Sequence
from typing import Any

FORBIDDEN_DATA_MODEL_KEYS = frozenset({"__proto__", "constructor", "prototype"})
_ARRAY_INDEX = re.compile(r"0|[1-9][0-9]*")
_BAD_ESCAPE = re.compile(r"~(?![01])")


def validate_json_pointer(path: str, *, allow_root: bool = False) -> str:
    """Validate a pointer, preserving Canvas's legacy '/' spelling for the root."""
    if not isinstance(path, str):
        raise ValueError("JSON pointer path must be a string.")
    cleaned = path.strip()
    if cleaned in ("", "/"):
        if allow_root:
            return "/"
        raise ValueError("JSON pointer path must not be root (`/`).")
    if not cleaned.startswith("/"):
        raise ValueError(f"JSON pointer path {path!r} must start with '/'.")
    for raw in cleaned.split("/")[1:]:
        if _BAD_ESCAPE.search(raw):
            raise ValueError(f"Invalid JSON pointer escape in {path!r}.")
        if _decode(raw) in FORBIDDEN_DATA_MODEL_KEYS:
            raise ValueError(f"Forbidden key {_decode(raw)!r} in JSON pointer {path!r}.")
    return cleaned


def _decode(segment: str) -> str:
    return segment.replace("~1", "/").replace("~0", "~")


def pointer_segments(path: str) -> tuple[str, ...]:
    cleaned = validate_json_pointer(path, allow_root=True)
    return () if cleaned == "/" else tuple(_decode(seg) for seg in cleaned[1:].split("/"))


def _array_index(segment: str, length: int) -> int:
    if not _ARRAY_INDEX.fullmatch(segment) or len(segment) > len(str(length)):
        raise ValueError(f"Invalid JSON pointer array index {segment!r}.")
    index = int(segment)
    if index >= length:
        raise ValueError(f"JSON pointer array index {index} is out of bounds.")
    return index


def get_json_pointer(data_model: Mapping[str, Any], path: str, default: Any = None) -> Any:
    """Read a value, returning the default for absent paths."""
    current: Any = data_model
    for segment in pointer_segments(path):
        if isinstance(current, Mapping) and segment in current:
            current = current[segment]
        elif isinstance(current, list):
            try:
                current = current[_array_index(segment, len(current))]
            except ValueError:
                return default
        else:
            return default
    return current


def _parent(document: dict[str, Any], segments: tuple[str, ...], *, create: bool) -> Any:
    current: Any = document
    for segment in segments:
        if isinstance(current, list):
            current = current[_array_index(segment, len(current))]
        elif isinstance(current, dict):
            if create and not isinstance(current.get(segment), (dict, list)):
                current[segment] = {}
            if segment not in current:
                return None
            current = current[segment]
        else:
            return None
    return current


def _set(document: dict[str, Any], path: str, value: Any) -> None:
    segments = pointer_segments(path)
    if not segments:
        if not isinstance(value, dict):
            raise ValueError("Root dataModel value must be a JSON object.")
        document.clear()
        document.update(copy.deepcopy(value))
        return
    parent = _parent(document, segments[:-1], create=True)
    if isinstance(parent, list):
        parent[_array_index(segments[-1], len(parent))] = copy.deepcopy(value)
    elif isinstance(parent, dict):
        parent[segments[-1]] = copy.deepcopy(value)
    else:
        raise ValueError(f"JSON pointer {path!r} traverses a scalar array element.")


def _delete(document: dict[str, Any], path: str) -> None:
    validate_json_pointer(path)
    segments = pointer_segments(path)
    parent = _parent(document, segments[:-1], create=False)
    if isinstance(parent, list):
        parent.pop(_array_index(segments[-1], len(parent)))
    elif isinstance(parent, dict):
        parent.pop(segments[-1], None)


def apply_pointer_patch(
    document: Mapping[str, Any], patch: Mapping[str, Any], deletes: Sequence[str] = (),
) -> dict[str, Any]:
    """Copy a document and apply assignments followed by ordered deletes."""
    updated = copy.deepcopy(dict(document))
    for path, value in patch.items():
        _set(updated, path, value)
    for path in deletes:
        _delete(updated, path)
    return updated


def set_json_pointer(data_model: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    return apply_pointer_patch(data_model, {path: value})


def delete_json_pointer(data_model: dict[str, Any], path: str) -> dict[str, Any]:
    return apply_pointer_patch(data_model, {}, (path,))
