"""Argument resolution and compact representations for Canvas MCP calls."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel
from pydantic_core import to_json, to_jsonable_python

from ara.core.canvas.binding_spec import ToolBinding
from ara.core.canvas.pointers import get_json_pointer

MAX_RESULT_PAYLOAD_BYTES = 96 * 1024

def resolve_binding_args(
    binding: ToolBinding,
    *,
    event_context: Mapping[str, Any] | None,
    data_model: Mapping[str, Any],
) -> dict[str, Any]:
    """Assemble MCP tool arguments from `static_args`, `input_map`, and `event.context`."""
    args: dict[str, Any] = {}
    for arg_name, ptr in binding.input_map.items():
        val = get_json_pointer(data_model, ptr, default=None)
        if binding.omit_empty_args and (val is None or (isinstance(val, str) and not val.strip())):
            continue
        args[arg_name] = copy.deepcopy(val)
    return overlay_binding_context(binding, args, event_context)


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


