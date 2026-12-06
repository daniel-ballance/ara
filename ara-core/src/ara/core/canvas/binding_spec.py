"""Canvas MCP binding declarations and canonical name matching."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ara.core.canvas.pointers import FORBIDDEN_DATA_MODEL_KEYS, get_json_pointer, validate_json_pointer

MAX_TOOL_BINDINGS_PER_TILE = 24
MAX_REFRESH_ON_TOOLS = 12
MAX_INPUT_MAP_ENTRIES = 32
_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")
_ACTION_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


class ToolBinding(BaseModel):
    """Declarative binding between a Canvas tile action and an MCP tool."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    tool: str
    input_map: dict[str, str] = Field(default_factory=dict, alias="inputMap")
    static_args: dict[str, Any] = Field(default_factory=dict, alias="staticArgs")
    result_path: str | None = Field(default=None, alias="resultPath")
    error_path: str | None = Field(default=None, alias="errorPath")
    loading_path: str | None = Field(default=None, alias="loadingPath")
    on_result_action: str | None = Field(default=None, alias="onResultAction")
    on_load: bool = Field(default=False, alias="onLoad")
    refresh_on: list[str] = Field(default_factory=list, alias="refreshOn")
    mirror: Literal["auto", "always", "off"] = "auto"
    confirm: bool | None = None
    confirm_message: str | None = Field(default=None, alias="confirmMessage")
    notify_agent: Literal["context", "none"] = Field(default="context", alias="notifyAgent")
    omit_empty_args: bool = Field(default=True, alias="omitEmptyArgs")

    @field_validator("tool")
    @classmethod
    def _validate_tool(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or not _TOOL_NAME_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid MCP tool name {value!r}: use 1-128 characters [A-Za-z0-9_.:/-]."
            )
        return cleaned

    @field_validator("input_map")
    @classmethod
    def _validate_input_map(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > MAX_INPUT_MAP_ENTRIES:
            raise ValueError(f"input_map exceeds maximum of {MAX_INPUT_MAP_ENTRIES} entries.")
        out: dict[str, str] = {}
        for arg_name, ptr in value.items():
            clean_arg = str(arg_name).strip()
            if not clean_arg or clean_arg in FORBIDDEN_DATA_MODEL_KEYS:
                raise ValueError(f"Invalid input_map argument key {arg_name!r}.")
            out[clean_arg] = validate_json_pointer(ptr)
        return out

    @field_validator("result_path", "error_path", "loading_path")
    @classmethod
    def _validate_optional_pointer(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_json_pointer(value)

    @field_validator("on_result_action")
    @classmethod
    def _validate_on_result_action(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned or not _ACTION_NAME_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid on_result_action {value!r}.")
        return cleaned

    @field_validator("refresh_on")
    @classmethod
    def _validate_refresh_on(cls, value: list[str]) -> list[str]:
        if len(value) > MAX_REFRESH_ON_TOOLS:
            raise ValueError(f"refresh_on exceeds maximum of {MAX_REFRESH_ON_TOOLS} tools.")
        seen: set[str] = set()
        out: list[str] = []
        for raw in value:
            cleaned = str(raw).strip()
            if not cleaned or not _TOOL_NAME_RE.fullmatch(cleaned):
                raise ValueError(f"Invalid refresh_on tool name {raw!r}.")
            if cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned)
        return out

    @field_validator("confirm_message")
    @classmethod
    def _validate_confirm_message(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned[:280] if cleaned else None


def validate_tool_bindings(
    raw: Mapping[str, Any] | None,
) -> dict[str, ToolBinding]:
    """Validate and normalize a tile's `tool_bindings` mapping."""
    if not raw:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("`tool_bindings` must be a mapping of action name -> ToolBinding.")
    if len(raw) > MAX_TOOL_BINDINGS_PER_TILE:
        raise ValueError(f"`tool_bindings` exceeds maximum of {MAX_TOOL_BINDINGS_PER_TILE} bindings.")
    out: dict[str, ToolBinding] = {}
    for action_name, raw_binding in raw.items():
        clean_name = str(action_name).strip()
        if not clean_name or not _ACTION_NAME_RE.fullmatch(clean_name):
            raise ValueError(f"Invalid tool binding action name {action_name!r}.")
        if isinstance(raw_binding, ToolBinding):
            out[clean_name] = raw_binding
        elif isinstance(raw_binding, Mapping):
            out[clean_name] = ToolBinding.model_validate(dict(raw_binding))
        else:
            raise ValueError(f"Tool binding for {action_name!r} must be an object.")
    return out


def tool_name_matches(
    binding_tool: str,
    *,
    server_name: str,
    raw_tool_name: str,
    exposed_name: str,
) -> bool:
    """Match a binding tool spec against a connected MCP server tool.

    Accepts canonical `"server:tool"`, prefixed `"server_tool"`, or exact
    exposed/unprefixed tool name.
    """
    spec = binding_tool.strip()
    if not spec:
        return False
    if ":" in spec:
        srv, tool = spec.split(":", 1)
        return srv == server_name and tool == raw_tool_name
    if spec in (exposed_name, raw_tool_name):
        return True
    return spec == f"{server_name}_{raw_tool_name}"




def binding_inputs_changed(
    bindings: Mapping[str, ToolBinding], before: Mapping[str, Any], after: Mapping[str, Any],
) -> bool:
    """Identify changes to data a declarative binding can pass to its tool."""
    from pydantic_core import to_json

    missing = object()
    for binding in bindings.values():
        for path in binding.input_map.values():
            previous = get_json_pointer(before, path, missing)
            current = get_json_pointer(after, path, missing)
            if missing is previous or missing is current:
                if previous is not current:
                    return True
            elif to_json(previous) != to_json(current):
                return True
    return False
