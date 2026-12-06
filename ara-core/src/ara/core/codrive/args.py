"""Argument resolution and compact representations for Canvas MCP calls."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel
from pydantic_core import to_json, to_jsonable_python

from ara.core.canvas.binding_spec import ToolBinding
from ara.core.canvas.pointers import FORBIDDEN_DATA_MODEL_KEYS, get_json_pointer

MAX_RESULT_PAYLOAD_BYTES = 96 * 1024
EXECUTOR_OWNED_PREVIEW_ARGS = frozenset({"plan_digest", "idempotency_key"})


def _set_nested_arg(target: dict[str, Any], arg_name: str, value: Any) -> None:
    if "." not in arg_name:
        target[arg_name] = value
        return
    parts = [p for p in arg_name.split(".") if p]
    if not parts or len(parts) > 4 or any(p in FORBIDDEN_DATA_MODEL_KEYS for p in parts):
        target[arg_name] = value
        return
    cursor = target
    for seg in parts[:-1]:
        existing = cursor.get(seg)
        if not isinstance(existing, dict):
            existing = {}
            cursor[seg] = existing
        cursor = existing
    cursor[parts[-1]] = value


def resolve_binding_args_with_taint(
    binding: ToolBinding,
    *,
    event_context: Mapping[str, Any] | None,
    data_model: Mapping[str, Any],
    page_state: Mapping[str, Any] | None = None,
    is_page_tainted: Callable[[str], bool] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Assemble MCP tool arguments from `static_args`, `input_map` (tile + `@page/*`), and `event.context`.

    Returns `(args, tainted)` where `tainted` is True if any resolved `@page/*` pointer was
    last written by the model (`NoTaintedSilentWrite`).
    """
    args: dict[str, Any] = {}
    tainted = False
    for arg_name, ptr in binding.input_map.items():
        if ptr.startswith("@page/"):
            page_ptr = ptr[len("@page"):]
            val = get_json_pointer(page_state or {}, page_ptr, default=None)
            if is_page_tainted is not None and is_page_tainted(page_ptr):
                tainted = True
        else:
            val = get_json_pointer(data_model, ptr, default=None)
        if binding.omit_empty_args and (val is None or (isinstance(val, str) and not val.strip())):
            continue
        _set_nested_arg(args, arg_name, copy.deepcopy(val))
    merged = overlay_binding_context(binding, args, event_context)
    if binding.preview_tool is not None:
        for reserved in EXECUTOR_OWNED_PREVIEW_ARGS:
            merged.pop(reserved, None)
    return merged, tainted


def resolve_binding_args(
    binding: ToolBinding,
    *,
    event_context: Mapping[str, Any] | None,
    data_model: Mapping[str, Any],
    page_state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble MCP tool arguments from `static_args`, `input_map`, and `event.context`."""
    args, _tainted = resolve_binding_args_with_taint(
        binding,
        event_context=event_context,
        data_model=data_model,
        page_state=page_state,
    )
    return args


def overlay_binding_context(
    binding: ToolBinding, args: dict[str, Any], event_context: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Apply explicit context and static arguments over resolved or approved inputs."""
    if event_context:
        for key, val in event_context.items():
            if binding.omit_empty_args and (val is None or (isinstance(val, str) and not val.strip())):
                args.pop(key, None)
                continue
            args[key] = copy.deepcopy(val)
    args.update(copy.deepcopy(binding.static_args))
    return args


def normalize_mcp_result(raw: Any) -> Any:
    """Convert an MCP tool return value into bounded, clean JSONable Python data."""
    val = raw
    # Unwrap Pydantic AI ToolReturn if present.
    if hasattr(val, "return_value"):
        val = val.return_value
    if isinstance(val, BaseModel):
        val = val.model_dump(mode="json")
    elif isinstance(val, str):
        stripped = val.strip()
        if (stripped.startswith("{") and stripped.endswith("}")) or (
            stripped.startswith("[") and stripped.endswith("]")
        ):
            try:
                val = json.loads(stripped)
            except json.JSONDecodeError:
                pass
    normalized = to_jsonable_python(val)
    encoded = to_json(normalized)
    if len(encoded) > MAX_RESULT_PAYLOAD_BYTES:
        return {
            "truncated": True,
            "preview": encoded[:2048].decode("utf-8", errors="replace"),
            "bytes": len(encoded),
        }
    return normalized


def compact_args_preview(args: Mapping[str, Any]) -> dict[str, Any]:
    """Return a bounded, human-readable preview of tool arguments for live activity events."""
    out: dict[str, Any] = {}
    for idx, (k, v) in enumerate(args.items()):
        if idx >= 8:
            break
        if isinstance(v, str) and len(v) > 80:
            out[str(k)] = v[:77] + "..."
        elif isinstance(v, (dict, list)):
            raw = to_json(to_jsonable_python(v)).decode("utf-8", errors="replace")
            out[str(k)] = raw if len(raw) <= 80 else raw[:77] + "..."
        else:
            out[str(k)] = to_jsonable_python(v)
    return out


def summarize_tool_result(result: Any) -> str:
    """Produce a compact 1-line summary of an MCP tool result for logs & toasts."""
    if isinstance(result, Mapping):
        if "summary" in result and isinstance(result["summary"], str):
            return result["summary"][:140]
        if "reason" in result and isinstance(result["reason"], str):
            return result["reason"][:140]
        if "items" in result and isinstance(result["items"], list):
            total = result.get("total", len(result["items"]))
            return f"{len(result['items'])} item(s) (total {total})"
        if "id" in result:
            return f"id={result['id']}"
        keys = ", ".join(list(result.keys())[:4])
        return f"ok ({keys})" if keys else "ok"
    if isinstance(result, list):
        return f"{len(result)} item(s)"
    if result is None:
        return "ok"
    text = str(result).strip().replace("\n", " ")
    return text[:140] if text else "ok"


