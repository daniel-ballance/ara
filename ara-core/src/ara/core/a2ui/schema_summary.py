"""Token-efficient prop-schema summarization from live A2UI `ComponentApi` JSON Schemas."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _format_inline_type(branch: Mapping[str, Any], defs: Mapping[str, Any]) -> str:
    if "enum" in branch:
        return f"enum({', '.join(map(str, branch['enum']))})"
    if "$ref" in branch:
        return str(branch["$ref"]).rsplit("/", 1)[-1]
    if "anyOf" in branch or "oneOf" in branch:
        summary = _summarize_prop_spec(branch, defs)
        if "enum" in summary:
            return f"enum({', '.join(map(str, summary['enum']))})"
        if "type" in summary:
            return str(summary["type"])
        return "any"
    if "allOf" in branch and isinstance(branch["allOf"], list) and branch["allOf"]:
        first = branch["allOf"][0]
        if isinstance(first, Mapping):
            return _format_inline_type(first, defs)
    if branch.get("type") == "array":
        items = branch.get("items")
        if isinstance(items, Mapping):
            resolved_items = items
            if "$ref" in items:
                ref_name = str(items["$ref"]).rsplit("/", 1)[-1]
                target = defs.get(ref_name)
                if isinstance(target, Mapping):
                    resolved_items = target
            if isinstance(resolved_items.get("properties"), Mapping):
                item_fields = [
                    f"{k}{'' if k in set(resolved_items.get('required') or []) else '?'}"
                    for k in resolved_items["properties"]
                ]
                return f"array<{{{', '.join(item_fields)}}}>"
            if "type" in resolved_items:
                return f"array<{resolved_items['type']}>"
            if "$ref" in items:
                return f"array<{str(items['$ref']).rsplit('/', 1)[-1]}>"
        return "array"
    if "type" in branch:
        return str(branch["type"])
    return "any"


def _summarize_prop_spec(raw_spec: Mapping[str, Any], defs: Mapping[str, Any]) -> dict[str, Any]:
    spec: dict[str, Any] = {}
    if "enum" in raw_spec:
        spec["enum"] = list(raw_spec["enum"])
        return spec
    if "$ref" in raw_spec:
        spec["type"] = str(raw_spec["$ref"]).rsplit("/", 1)[-1]
        return spec
    if "allOf" in raw_spec and isinstance(raw_spec["allOf"], list) and raw_spec["allOf"]:
        first = raw_spec["allOf"][0]
        if isinstance(first, Mapping):
            return _summarize_prop_spec(first, defs)
    union_key = "anyOf" if "anyOf" in raw_spec else ("oneOf" if "oneOf" in raw_spec else None)
    if union_key is not None and isinstance(raw_spec[union_key], list):
        non_null = [
            b
            for b in raw_spec[union_key]
            if isinstance(b, Mapping) and b.get("type") != "null"
        ]
        if len(non_null) == 1:
            return _summarize_prop_spec(non_null[0], defs)
        parts: list[str] = []
        for branch in non_null:
            formatted = _format_inline_type(branch, defs)
            if formatted not in parts:
                parts.append(formatted)
        part_set = set(parts)
        if part_set == {"string", "DataBinding", "FunctionCall"}:
            spec["type"] = "DynamicString"
        elif part_set == {"boolean", "DataBinding", "FunctionCall"}:
            spec["type"] = "DynamicBoolean"
        elif part_set in (
            {"number", "DataBinding", "FunctionCall"},
            {"number", "integer", "DataBinding", "FunctionCall"},
        ):
            spec["type"] = "DynamicNumber"
        elif part_set == {"array<string>", "DataBinding", "FunctionCall"}:
            spec["type"] = "array<string> | DataBinding"
        elif parts:
            spec["type"] = " | ".join(parts)
        return spec
    if raw_spec.get("type") == "array":
        items = raw_spec.get("items")
        resolved_items = items
        if isinstance(items, Mapping) and "$ref" in items:
            ref_name = str(items["$ref"]).rsplit("/", 1)[-1]
            target = defs.get(ref_name)
            if isinstance(target, Mapping):
                resolved_items = target
        if isinstance(resolved_items, Mapping) and isinstance(resolved_items.get("properties"), Mapping):
            item_props: dict[str, Any] = {}
            item_req = set(resolved_items.get("required") or [])
            for ik, iv in resolved_items["properties"].items():
                if isinstance(iv, Mapping):
                    label = _format_inline_type(iv, defs)
                    if ik in item_req:
                        label = f"{label} (required)"
                    item_props[ik] = label
            spec["items"] = item_props
        elif isinstance(resolved_items, Mapping) and "type" in resolved_items:
            spec["type"] = f"array<{resolved_items['type']}>"
        elif isinstance(items, Mapping) and "$ref" in items:
            spec["type"] = f"array<{str(items['$ref']).rsplit('/', 1)[-1]}>"
        else:
            spec["type"] = "array"
        return spec
    if raw_spec.get("type") == "object" and isinstance(raw_spec.get("properties"), Mapping):
        sub_req = set(raw_spec.get("required") or [])
        spec["fields"] = {
            k: _format_inline_type(v, defs) + (" (required)" if k in sub_req else "")
            for k, v in raw_spec["properties"].items()
            if isinstance(v, Mapping)
        }
        return spec
    if "type" in raw_spec:
        spec["type"] = str(raw_spec["type"])
    return spec


def summarize_schema_props(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Derive a concise, token-efficient prop spec straight from a live `ComponentApi` JSON schema."""
    props = schema.get("properties")
    if not isinstance(props, Mapping):
        return {}
    raw_defs = schema.get("$defs")
    defs: Mapping[str, Any] = raw_defs if isinstance(raw_defs, Mapping) else {}
    required = set(schema.get("required") or [])
    out: dict[str, Any] = {}
    for prop_name, raw_spec in props.items():
        if prop_name in ("id", "component", "weight", "@catalogId", "@accessibility", "@metadata"):
            continue
        if not isinstance(raw_spec, Mapping):
            continue
        spec = _summarize_prop_spec(raw_spec, defs)
        # Keep authoring constraints alongside the type so a renderer can teach
        # a model the valid range and the meaning of an unfamiliar property.
        for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
                    "minLength", "maxLength", "minItems", "maxItems", "format"):
            if key in raw_spec:
                spec[key] = raw_spec[key]
        if isinstance(description := raw_spec.get("description"), str) and description.strip():
            spec["description"] = " ".join(description.split())[:300]
        if prop_name in required:
            spec = {"required": True, **spec}
        out[prop_name] = spec
    return out
