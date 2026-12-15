"""Pure client-side A2UI function-call mutations (`setData`, `mergeData`, `toggleData`, `resetData`, `batch`)."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

lazy from a2ui.core.state.data_model import DataModel

from ara.tui.widgets.a2ui.icons import safe_open_url

CLIENT_ACTION_CALLS: frozenset[str] = frozenset({
    "setData",
    "mergeData",
    "toggleData",
    "resetData",
    "batch",
})


def _normalize_pointer(raw_path: str) -> str:
    cleaned = raw_path.strip()
    if not cleaned or cleaned == "/":
        return "/"
    return cleaned if cleaned.startswith("/") else f"/{cleaned}"


def _json_pointer_child(base: str, key: str) -> str:
    escaped = key.replace("~", "~0").replace("/", "~1")
    norm_base = _normalize_pointer(base)
    if norm_base == "/":
        return f"/{escaped}"
    return f"{norm_base.rstrip('/')}/{escaped}"


def apply_client_function_call(
    surface: Any,
    node: Any,
    fn_call: Mapping[str, Any],
    *,
    drafts: dict[str, Any],
    initial_data_model: dict[str, Any] | None,
) -> tuple[bool, str | None]:
    """Execute Ara client-side state functionCalls and keep `drafts` normalized to JSON pointers.

    Returns `(mutated, open_url)`.
    """

    def _exec_one(call_obj: Mapping[str, Any]) -> tuple[bool, str | None]:
        name = call_obj.get("@call")
        raw_args = call_obj.get("args")
        args: Mapping[str, Any] = raw_args if isinstance(raw_args, Mapping) else {}
        if name == "openUrl":
            return False, safe_open_url(node.data_context.resolve_dynamic_value(args.get("url")))
        if name == "setData" and isinstance(raw_path := args.get("path"), str) and raw_path:
            ptr = _normalize_pointer(raw_path)
            val = node.data_context.resolve_dynamic_value(args.get("value"))
            surface.data_model.set(ptr, copy.deepcopy(val))
            drafts[ptr] = copy.deepcopy(val)
            return True, None
        if name == "toggleData" and isinstance(raw_path := args.get("path"), str) and raw_path:
            ptr = _normalize_pointer(raw_path)
            cur = surface.data_model.get(ptr)
            nxt = not bool(cur)
            surface.data_model.set(ptr, nxt)
            drafts[ptr] = nxt
            return True, None
        if name == "mergeData" and isinstance(raw_values := args.get("values"), Mapping):
            resolved_vals = {
                str(k): copy.deepcopy(node.data_context.resolve_dynamic_value(v))
                for k, v in raw_values.items()
                if k not in ("__proto__", "constructor", "prototype")
            }
            target_path = _normalize_pointer(str(args.get("path") or "/"))
            existing = surface.data_model.get(target_path)
            merged = {**(existing if isinstance(existing, dict) else {}), **resolved_vals}
            surface.data_model.set(target_path, merged)
            if target_path == "/":
                for k, v in resolved_vals.items():
                    drafts[_json_pointer_child("/", k)] = copy.deepcopy(v)
            else:
                drafts[target_path] = copy.deepcopy(merged)
            return True, None
        if name == "resetData":
            raw_reset_values = args.get("values")
            src = (
                copy.deepcopy(dict(raw_reset_values))
                if isinstance(raw_reset_values, Mapping)
                else copy.deepcopy(initial_data_model or {})
            )
            paths = args.get("paths")
            if isinstance(paths, list) and paths:
                src_model = DataModel(src)
                for raw_p in paths[:64]:
                    if isinstance(raw_p, str) and raw_p:
                        ptr = _normalize_pointer(raw_p)
                        val = copy.deepcopy(src_model.get(ptr))
                        surface.data_model.set(ptr, val)
                        drafts[ptr] = val
            else:
                surface.data_model.set("/", src)
                drafts.clear()
            return True, None
        return False, None

    if fn_call.get("@call") == "batch":
        raw_batch_args = fn_call.get("args")
        batch_args: Mapping[str, Any] = raw_batch_args if isinstance(raw_batch_args, Mapping) else {}
        raw_calls = batch_args.get("calls")
        calls: list[Any] = raw_calls if isinstance(raw_calls, list) else []
        changed = False
        open_url: str | None = None
        for sub in calls[:16]:
            if isinstance(sub, Mapping) and sub.get("@call") != "batch":
                sub_changed, sub_url = _exec_one(sub)
                changed = changed or sub_changed
                if sub_url:
                    open_url = sub_url
        return changed, open_url
    return _exec_one(fn_call)
