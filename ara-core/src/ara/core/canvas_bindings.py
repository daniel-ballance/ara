"""Declarative Canvas action -> MCP tool bindings and live co-execution mirroring.

100% UI-framework-free (only stdlib + Pydantic). Keeps A2UI v1.0 components
completely standard: a `Button` emits a canonical `event: { name, context }`,
and the tile's `tool_bindings[name]` declares how that action maps to an MCP
tool, where its inputs/outputs live in `dataModel`, and how agent calls to the
same MCP tool mirror live onto the Canvas.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_core import to_json, to_jsonable_python

if TYPE_CHECKING:
    from ara.core.canvas import CanvasCommit, SurfaceRecord, ThreadSurfaceState

logger = logging.getLogger(__name__)

CANVAS_ACTIVITY_EVENT_NAME = "ara.canvas.activity"

MAX_TOOL_BINDINGS_PER_TILE = 24
MAX_REFRESH_ON_TOOLS = 12
MAX_INPUT_MAP_ENTRIES = 32
MAX_RESULT_PAYLOAD_BYTES = 96 * 1024

_FORBIDDEN_POINTER_SEGMENTS = frozenset({"__proto__", "constructor", "prototype"})
_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")
_ACTION_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def validate_json_pointer(path: str, *, allow_root: bool = False) -> str:
    """Validate an RFC 6901 JSON Pointer and reject prototype-pollution segments."""
    if not isinstance(path, str):
        raise ValueError("JSON pointer path must be a string.")
    cleaned = path.strip()
    if cleaned == "" or cleaned == "/":
        if allow_root:
            return "/"
        raise ValueError("JSON pointer path must not be root (`/`).")
    if not cleaned.startswith("/"):
        raise ValueError(f"JSON pointer path {path!r} must start with '/'.")
    for raw_seg in cleaned.split("/")[1:]:
        seg = raw_seg.replace("~1", "/").replace("~0", "~")
        if seg in _FORBIDDEN_POINTER_SEGMENTS:
            raise ValueError(f"Forbidden key {seg!r} in JSON pointer {path!r}.")
    return cleaned


def _decode_pointer_segments(path: str) -> list[str]:
    cleaned = validate_json_pointer(path, allow_root=True)
    if cleaned == "/":
        return []
    return [seg.replace("~1", "/").replace("~0", "~") for seg in cleaned.split("/")[1:]]


def get_json_pointer(data_model: Mapping[str, Any], path: str, default: Any = None) -> Any:
    """Read a value at an RFC 6901 JSON Pointer from `data_model`."""
    cur: Any = data_model
    for seg in _decode_pointer_segments(path):
        if isinstance(cur, Mapping) and seg in cur:
            cur = cur[seg]
        elif isinstance(cur, list) and seg.isdigit():
            idx = int(seg)
            if 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return default
        else:
            return default
    return cur


def set_json_pointer(data_model: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    """Return a copy of `data_model` with `value` written at RFC 6901 `path`."""
    segments = _decode_pointer_segments(path)
    if not segments:
        if not isinstance(value, dict):
            raise ValueError("Root dataModel value must be a JSON object.")
        return copy.deepcopy(value)
    out = copy.deepcopy(data_model)
    cur: dict[str, Any] = out
    for seg in segments[:-1]:
        nxt = cur.get(seg)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[seg] = nxt
        cur = nxt
    cur[segments[-1]] = copy.deepcopy(value)
    return out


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
            if not clean_arg or clean_arg in _FORBIDDEN_POINTER_SEGMENTS:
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


class CanvasActivityEvent(BaseModel):
    """Ephemeral live activity broadcast (`CUSTOM("ara.canvas.activity", ...)`) for co-driving."""

    model_config = ConfigDict(populate_by_name=True)

    call_id: str = Field(alias="callId")
    thread_id: str = Field(alias="threadId")
    instance_id: str = Field(alias="instanceId")
    surface_id: str = Field(alias="surfaceId")
    page_id: str = Field(alias="pageId")
    action_id: str = Field(alias="actionId")
    component_id: str | None = Field(default=None, alias="componentId")
    actor: Literal["model", "user"] = "model"
    tool: str
    phase: Literal["running", "completed", "failed"]
    args_preview: dict[str, Any] = Field(default_factory=dict, alias="argsPreview")
    summary: str | None = None
    duration_ms: int | None = Field(default=None, alias="durationMs")

    def to_wire_value(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


@dataclass(frozen=True, slots=True)
class ResolvedMCPToolInfo:
    """Metadata describing a live MCP tool resolved across connected servers."""

    server_name: str
    raw_tool_name: str
    exposed_name: str
    title: str | None = None
    read_only: bool = False
    destructive: bool = False
    annotations: dict[str, Any] = field(default_factory=dict)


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
    if spec == exposed_name or spec == raw_tool_name:
        return True
    if spec == f"{server_name}_{raw_tool_name}":
        return True
    return False


def resolve_binding_args(
    binding: ToolBinding,
    *,
    event_context: Mapping[str, Any] | None,
    data_model: Mapping[str, Any],
) -> dict[str, Any]:
    """Assemble MCP tool arguments from `static_args`, `input_map`, and `event.context`."""
    args: dict[str, Any] = copy.deepcopy(dict(binding.static_args))
    for arg_name, ptr in binding.input_map.items():
        val = get_json_pointer(data_model, ptr, default=None)
        if binding.omit_empty_args and (val is None or (isinstance(val, str) and not val.strip())):
            continue
        args[arg_name] = copy.deepcopy(val)
    if event_context:
        for key, val in event_context.items():
            if binding.omit_empty_args and (val is None or (isinstance(val, str) and not val.strip())):
                args.pop(key, None)
                continue
            args[key] = copy.deepcopy(val)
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
            except Exception:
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


def should_require_confirmation(
    binding: ToolBinding,
    *,
    tool_info: ResolvedMCPToolInfo,
    trusted_template: bool,
) -> tuple[bool, str | None]:
    """Decide whether a human click on a tool-bound button needs an explicit confirm modal.

    Security invariant:
    - Read-only tools (`readOnlyHint=True`) run directly unless `binding.confirm is True`.
    - Mutating tools on *ad-hoc model-authored* (untrusted) tiles ALWAYS require
      confirmation showing the real MCP tool name & args so UI-redressing cannot
      disguise a mutating/destructive tool behind a harmless label.
    - Mutating tools on workspace/user/package templates (`trusted_template=True`)
      confirm when `binding.confirm is True` or (`binding.confirm is None` and
      `tool_info.destructive`).
    """
    if tool_info.read_only:
        if binding.confirm is True:
            return True, binding.confirm_message or f"Run {tool_info.title or tool_info.exposed_name}?"
        return False, None
    if not trusted_template:
        reason = (
            binding.confirm_message
            or f"This button on a model-authored tile will invoke MCP tool `{tool_info.exposed_name}`."
        )
        return True, reason
    if binding.confirm is True or (binding.confirm is None and tool_info.destructive):
        reason = (
            binding.confirm_message
            or (
                f"Destructive action: run `{tool_info.exposed_name}`?"
                if tool_info.destructive
                else f"Run `{tool_info.exposed_name}`?"
            )
        )
        return True, reason
    return False, None


class CanvasToolBindingExecutor:
    """Executes human-clicked Canvas tool bindings and mirrors live agent MCP calls."""

    def __init__(
        self,
        *,
        get_surface_lock: Callable[[str], asyncio.Lock],
        get_surface_state: Callable[[str], ThreadSurfaceState],
        commit_surface_state: Callable[..., Awaitable[Any]],
        publish_activity: Callable[[str, CanvasActivityEvent], None],
        resolve_mcp_tool: Callable[[str], Awaitable[ResolvedMCPToolInfo | None]],
        invoke_mcp_tool: Callable[[str, dict[str, Any], str], Awaitable[Any]],
        run_monty_handler: Callable[..., Awaitable[Any]] | None = None,
        record_user_event: Callable[[str, str, str], None] | None = None,
        spawn_bg_task: Callable[[Awaitable[Any]], None] | None = None,
    ) -> None:
        self._get_surface_lock = get_surface_lock
        self._get_surface_state = get_surface_state
        self._commit_surface_state = commit_surface_state
        self._publish_activity = publish_activity
        self._resolve_mcp_tool = resolve_mcp_tool
        self._invoke_mcp_tool = invoke_mcp_tool
        self._run_monty_handler = run_monty_handler
        self._record_user_event = record_user_event
        self._spawn_bg_task = spawn_bg_task
        # Track active mirrored agent calls: call_id -> list[(instance_id, action_id, component_id)]
        self._active_agent_mirrors: dict[str, list[tuple[str, str, str | None]]] = {}

    def _find_button_component_id(self, rec: SurfaceRecord, action_id: str) -> str | None:
        from ara.core.a2ui import extract_button_actions
        from ara.core.canvas import A2UIPayload

        if not isinstance(rec.payload, A2UIPayload):
            return None
        for comp_id, act in extract_button_actions(rec.payload.components).items():
            if act == action_id:
                return comp_id
        return None

    async def execute_human_binding(
        self,
        *,
        thread_id: str,
        instance_id: str,
        action_id: str,
        source_component_id: str,
        label: str,
        event_context: Mapping[str, Any] | None,
        client_data_model: Mapping[str, Any] | None,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        """Run a tile's declarative MCP `ToolBinding` directly on user click (0 LLM tokens)."""
        from ara.core.canvas import A2UIPayload

        async with self._get_surface_lock(thread_id):
            state = self._get_surface_state(thread_id)
            rec = state.get_active(instance_id)
            if rec is None or not isinstance(rec.payload, A2UIPayload):
                raise LookupError(f"Surface {instance_id!r} is no longer active.")
            binding = rec.payload.tool_bindings.get(action_id)
            if binding is None:
                raise LookupError(f"No MCP tool binding for action {action_id!r}.")
            base_model = (
                dict(client_data_model)
                if isinstance(client_data_model, Mapping)
                else dict(rec.payload.data_model)
            )
            trusted_template = rec.payload.trusted_template
            surface_id = rec.surface_id
            page_id = rec.page_id
            placement = rec.placement
            handler_code = rec.payload.handler_code

        tool_info = await self._resolve_mcp_tool(binding.tool)
        if tool_info is None:
            raise ValueError(
                f"MCP tool {binding.tool!r} is not connected. Open `/mcp` to check server status."
            )

        args = resolve_binding_args(
            binding,
            event_context=event_context,
            data_model=base_model,
        )

        needs_confirm, reason = should_require_confirmation(
            binding,
            tool_info=tool_info,
            trusted_template=trusted_template,
        )
        if needs_confirm and not confirmed:
            return {
                "ok": False,
                "code": "confirmation_required",
                "mode": "mcp_tool",
                "instanceId": instance_id,
                "confirmation": {
                    "tool": tool_info.exposed_name,
                    "server": tool_info.server_name,
                    "title": tool_info.title or tool_info.exposed_name,
                    "args": to_jsonable_python(args),
                    "destructive": tool_info.destructive,
                    "trustedTemplate": trusted_template,
                    "reason": reason,
                },
            }

        call_id = f"u_{uuid4().hex[:10]}"
        started = time.monotonic()
        self._publish_activity(
            thread_id,
            CanvasActivityEvent(
                call_id=call_id,
                thread_id=thread_id,
                instance_id=instance_id,
                surface_id=surface_id,
                page_id=page_id,
                action_id=action_id,
                component_id=source_component_id,
                actor="user",
                tool=tool_info.exposed_name,
                phase="running",
                args_preview=compact_args_preview(args),
            ),
        )

        if placement == "canvas":
            await self._apply_loading_state(
                thread_id=thread_id,
                instance_id=instance_id,
                binding=binding,
                base_model=base_model,
                loading=True,
                actor="user",
            )

        raw_result: Any = None
        err_text: str | None = None
        try:
            raw_result = await self._invoke_mcp_tool(binding.tool, args, thread_id)
        except Exception as exc:
            err_text = str(exc).strip() or type(exc).__name__

        duration_ms = int((time.monotonic() - started) * 1000)
        normalized = None if err_text is not None else normalize_mcp_result(raw_result)
        summary = err_text if err_text is not None else summarize_tool_result(normalized)

        updated_model, handler_message = await self._apply_tool_outcome(
            thread_id=thread_id,
            instance_id=instance_id,
            action_id=action_id,
            label=label,
            binding=binding,
            base_model=base_model,
            handler_code=handler_code,
            placement=placement,
            actor="user",
            args=args,
            result=normalized,
            error=err_text,
        )

        self._publish_activity(
            thread_id,
            CanvasActivityEvent(
                call_id=call_id,
                thread_id=thread_id,
                instance_id=instance_id,
                surface_id=surface_id,
                page_id=page_id,
                action_id=action_id,
                component_id=source_component_id,
                actor="user",
                tool=tool_info.exposed_name,
                phase="failed" if err_text else "completed",
                args_preview=compact_args_preview(args),
                summary=summary,
                duration_ms=duration_ms,
            ),
        )

        if binding.notify_agent == "context" and self._record_user_event is not None:
            status_word = f"failed ({err_text[:80]})" if err_text else f"ok ({summary[:80]})"
            arg_str = ", ".join(f"{k}={v!r}" for k, v in list(compact_args_preview(args).items())[:4])
            self._record_user_event(
                thread_id,
                "mcp_tool",
                f"user ran {tool_info.exposed_name}({arg_str}) on tile {surface_id!r} -> {status_word}",
            )

        if err_text is None:
            self._schedule_refresh_on(
                thread_id=thread_id,
                tool_info=tool_info,
                exclude_instance_action=(instance_id, action_id),
            )

        resp: dict[str, Any] = {
            "ok": err_text is None,
            "mode": "mcp_tool",
            "tool": tool_info.exposed_name,
            "instanceId": instance_id,
            "durationMs": duration_ms,
        }
        if err_text is not None:
            resp["detail"] = err_text
        if handler_message:
            resp["message"] = handler_message
        elif err_text is None and summary:
            resp["message"] = f"{tool_info.title or tool_info.exposed_name}: {summary}"
        if placement != "canvas" and updated_model is not None:
            resp["dataModel"] = updated_model
        return resp

    async def hydrate_on_load(self, thread_id: str, instance_ids: Sequence[str] | None = None) -> None:
        """Execute read-only `on_load=True` bindings on mounted Canvas tiles (0 LLM tokens)."""
        from ara.core.canvas import A2UIPayload

        state = self._get_surface_state(thread_id)
        target_ids = set(instance_ids) if instance_ids is not None else None
        jobs: list[tuple[str, str, ToolBinding]] = []
        for rec in state.active_canvas_records():
            if target_ids is not None and rec.instance_id not in target_ids:
                continue
            if not isinstance(rec.payload, A2UIPayload):
                continue
            for action_id, binding in rec.payload.tool_bindings.items():
                if binding.on_load:
                    jobs.append((rec.instance_id, action_id, binding))

        if not jobs:
            return

        async def _run_one(iid: str, act_id: str, binding: ToolBinding) -> None:
            try:
                tool_info = await self._resolve_mcp_tool(binding.tool)
                if tool_info is None or not tool_info.read_only:
                    return
                await self._run_readonly_refresh(
                    thread_id=thread_id,
                    instance_id=iid,
                    action_id=act_id,
                    binding=binding,
                    tool_info=tool_info,
                )
            except Exception:
                logger.debug("on_load hydration failed for %s.%s", iid, act_id, exc_info=True)

        await asyncio.gather(*(_run_one(iid, act_id, b) for iid, act_id, b in jobs))

    async def on_agent_tool_start(
        self,
        *,
        thread_id: str,
        server_name: str,
        raw_tool_name: str,
        exposed_name: str,
        args: Mapping[str, Any],
        call_id: str,
    ) -> None:
        """Mirror an in-flight agent MCP tool call onto matching Canvas tiles."""
        from ara.core.canvas import A2UIPayload

        matches = self._find_mirror_targets(
            thread_id=thread_id,
            server_name=server_name,
            raw_tool_name=raw_tool_name,
            exposed_name=exposed_name,
        )
        if not matches:
            return
        self._active_agent_mirrors[call_id] = [
            (rec.instance_id, act_id, comp_id) for rec, act_id, _b, comp_id in matches
        ]
        for rec, act_id, binding, comp_id in matches:
            self._publish_activity(
                thread_id,
                CanvasActivityEvent(
                    call_id=call_id,
                    thread_id=thread_id,
                    instance_id=rec.instance_id,
                    surface_id=rec.surface_id,
                    page_id=rec.page_id,
                    action_id=act_id,
                    component_id=comp_id,
                    actor="model",
                    tool=exposed_name,
                    phase="running",
                    args_preview=compact_args_preview(args),
                ),
            )
            # Mirror input_map fields & loading_path onto the tile so the user sees the agent fill them in.
            if binding.input_map or binding.loading_path:
                async with self._get_surface_lock(thread_id):
                    cur_state = self._get_surface_state(thread_id)
                    cur_rec = cur_state.get_active(rec.instance_id)
                    if cur_rec is None or cur_rec.placement != "canvas" or not isinstance(cur_rec.payload, A2UIPayload):
                        continue
                    next_dm = dict(cur_rec.payload.data_model)
                    for arg_name, ptr in binding.input_map.items():
                        if arg_name in args:
                            next_dm = set_json_pointer(next_dm, ptr, to_jsonable_python(args[arg_name]))
                    if binding.loading_path:
                        next_dm = set_json_pointer(next_dm, binding.loading_path, True)
                    if binding.error_path:
                        next_dm = set_json_pointer(next_dm, binding.error_path, "")
                    next_state, commit, _ = cur_state.update_surface(
                        surface_ref=cur_rec.instance_id,
                        actor="model",
                        data_model=next_dm,
                    )
                    if next_state is not cur_state:
                        await self._commit_surface_state(
                            thread_id, next_state, commit, via_active_stream=False
                        )

    async def on_agent_tool_finish(
        self,
        *,
        thread_id: str,
        server_name: str,
        raw_tool_name: str,
        exposed_name: str,
        args: Mapping[str, Any],
        call_id: str,
        result: Any = None,
        error: str | None = None,
        duration_ms: int = 0,
    ) -> None:
        """Commit mirrored agent MCP results to bound Canvas tiles and trigger `refresh_on`."""
        from ara.core.canvas import A2UIPayload

        mirrored = self._active_agent_mirrors.pop(call_id, None)
        if mirrored:
            normalized = None if error is not None else normalize_mcp_result(result)
            summary = error if error is not None else summarize_tool_result(normalized)
            for iid, act_id, comp_id in mirrored:
                cur_state = self._get_surface_state(thread_id)
                cur_rec = cur_state.get_active(iid)
                if cur_rec is None or cur_rec.placement != "canvas" or not isinstance(cur_rec.payload, A2UIPayload):
                    continue
                binding = cur_rec.payload.tool_bindings.get(act_id)
                if binding is None:
                    continue
                await self._apply_tool_outcome(
                    thread_id=thread_id,
                    instance_id=iid,
                    action_id=act_id,
                    label=exposed_name,
                    binding=binding,
                    base_model=dict(cur_rec.payload.data_model),
                    handler_code=cur_rec.payload.handler_code,
                    placement="canvas",
                    actor="model",
                    args=dict(args),
                    result=normalized,
                    error=error,
                )
                self._publish_activity(
                    thread_id,
                    CanvasActivityEvent(
                        call_id=call_id,
                        thread_id=thread_id,
                        instance_id=iid,
                        surface_id=cur_rec.surface_id,
                        page_id=cur_rec.page_id,
                        action_id=act_id,
                        component_id=comp_id,
                        actor="model",
                        tool=exposed_name,
                        phase="failed" if error else "completed",
                        args_preview=compact_args_preview(args),
                        summary=summary,
                        duration_ms=duration_ms,
                    ),
                )

        if error is None:
            tool_info = ResolvedMCPToolInfo(
                server_name=server_name,
                raw_tool_name=raw_tool_name,
                exposed_name=exposed_name,
            )
            self._schedule_refresh_on(thread_id=thread_id, tool_info=tool_info)

    def _find_mirror_targets(
        self,
        *,
        thread_id: str,
        server_name: str,
        raw_tool_name: str,
        exposed_name: str,
    ) -> list[tuple[SurfaceRecord, str, ToolBinding, str | None]]:
        from ara.core.canvas import A2UIPayload

        state = self._get_surface_state(thread_id)
        out: list[tuple[SurfaceRecord, str, ToolBinding, str | None]] = []
        for rec in state.active_canvas_records():
            if not isinstance(rec.payload, A2UIPayload) or not rec.payload.tool_bindings:
                continue
            for act_id, binding in rec.payload.tool_bindings.items():
                if binding.mirror == "off":
                    continue
                if tool_name_matches(
                    binding.tool,
                    server_name=server_name,
                    raw_tool_name=raw_tool_name,
                    exposed_name=exposed_name,
                ):
                    comp_id = self._find_button_component_id(rec, act_id)
                    out.append((rec, act_id, binding, comp_id))
                    break
        return out

    async def _apply_loading_state(
        self,
        *,
        thread_id: str,
        instance_id: str,
        binding: ToolBinding,
        base_model: dict[str, Any],
        loading: bool,
        actor: Literal["user", "model"],
    ) -> None:
        if not binding.loading_path and not binding.error_path:
            return
        next_dm = copy.deepcopy(base_model)
        if binding.loading_path:
            next_dm = set_json_pointer(next_dm, binding.loading_path, loading)
        if loading and binding.error_path:
            next_dm = set_json_pointer(next_dm, binding.error_path, "")
        async with self._get_surface_lock(thread_id):
            cur_state = self._get_surface_state(thread_id)
            if cur_state.get_active(instance_id) is None:
                return
            next_state, commit, _ = cur_state.update_surface(
                surface_ref=instance_id,
                actor=actor,
                data_model=next_dm,
            )
            if next_state is not cur_state:
                await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)

    async def _apply_tool_outcome(
        self,
        *,
        thread_id: str,
        instance_id: str,
        action_id: str,
        label: str,
        binding: ToolBinding,
        base_model: dict[str, Any],
        handler_code: str | None,
        placement: str,
        actor: Literal["user", "model"],
        args: dict[str, Any],
        result: Any,
        error: str | None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        next_dm = copy.deepcopy(base_model)
        mutated = False
        if binding.loading_path:
            next_dm = set_json_pointer(next_dm, binding.loading_path, False)
            mutated = True
        if error is not None:
            if binding.error_path:
                next_dm = set_json_pointer(next_dm, binding.error_path, error)
                mutated = True
        else:
            if binding.error_path:
                next_dm = set_json_pointer(next_dm, binding.error_path, "")
                mutated = True
            if binding.result_path:
                next_dm = set_json_pointer(next_dm, binding.result_path, result)
                mutated = True

        handler_components: list[dict[str, Any]] | None = None
        handler_remove_ids: list[str] | None = None
        handler_title: str | None = None
        handler_message: str | None = None

        if (
            error is None
            and binding.on_result_action
            and handler_code
            and self._run_monty_handler is not None
        ):
            try:
                outcome = await self._run_monty_handler(
                    handler_code,
                    action=binding.on_result_action,
                    state=next_dm,
                    context={"result": result, "args": args, "actor": actor},
                )
                if getattr(outcome, "handled", False):
                    if outcome.data_model is not None:
                        next_dm = outcome.data_model
                        mutated = True
                    handler_components = outcome.components
                    handler_remove_ids = outcome.remove_component_ids
                    handler_title = outcome.title
                    handler_message = outcome.message
            except Exception as exc:
                logger.warning("on_result_action %r failed: %s", binding.on_result_action, exc)
                if binding.error_path:
                    next_dm = set_json_pointer(next_dm, binding.error_path, str(exc))
                    mutated = True

        if placement == "canvas":
            async with self._get_surface_lock(thread_id):
                cur_state = self._get_surface_state(thread_id)
                if cur_state.get_active(instance_id) is None:
                    return next_dm, handler_message
                if mutated or handler_components or handler_remove_ids or handler_title:
                    next_state, commit, _ = cur_state.update_surface(
                        surface_ref=instance_id,
                        actor=actor,
                        components=handler_components,
                        remove_component_ids=handler_remove_ids,
                        data_model=next_dm,
                        title=handler_title,
                    )
                    await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
                else:
                    next_state, commit = cur_state.record_interaction(
                        instance_id=instance_id,
                        action_id=action_id,
                        label=label,
                        status="failed" if error else "completed",
                    )
                    if commit is not None and next_state is not cur_state:
                        await self._commit_surface_state(thread_id, next_state, commit, via_active_stream=False)
            return next_dm, handler_message

        return (next_dm if mutated else None), handler_message

    def _schedule_refresh_on(
        self,
        *,
        thread_id: str,
        tool_info: ResolvedMCPToolInfo,
        exclude_instance_action: tuple[str, str] | None = None,
    ) -> None:
        from ara.core.canvas import A2UIPayload

        state = self._get_surface_state(thread_id)
        targets: list[tuple[str, str, ToolBinding]] = []
        for rec in state.active_canvas_records():
            if not isinstance(rec.payload, A2UIPayload):
                continue
            for act_id, binding in rec.payload.tool_bindings.items():
                if exclude_instance_action == (rec.instance_id, act_id):
                    continue
                if any(
                    tool_name_matches(
                        watched,
                        server_name=tool_info.server_name,
                        raw_tool_name=tool_info.raw_tool_name,
                        exposed_name=tool_info.exposed_name,
                    )
                    for watched in binding.refresh_on
                ):
                    targets.append((rec.instance_id, act_id, binding))

        if not targets:
            return

        async def _run_all() -> None:
            for iid, act_id, binding in targets:
                try:
                    refresh_info = await self._resolve_mcp_tool(binding.tool)
                    if refresh_info is None or not refresh_info.read_only:
                        continue
                    await self._run_readonly_refresh(
                        thread_id=thread_id,
                        instance_id=iid,
                        action_id=act_id,
                        binding=binding,
                        tool_info=refresh_info,
                    )
                except Exception:
                    logger.debug("refresh_on failed for %s.%s", iid, act_id, exc_info=True)

        if self._spawn_bg_task is not None:
            self._spawn_bg_task(_run_all())

    async def _run_readonly_refresh(
        self,
        *,
        thread_id: str,
        instance_id: str,
        action_id: str,
        binding: ToolBinding,
        tool_info: ResolvedMCPToolInfo,
    ) -> None:
        from ara.core.canvas import A2UIPayload

        state = self._get_surface_state(thread_id)
        rec = state.get_active(instance_id)
        if rec is None or rec.placement != "canvas" or not isinstance(rec.payload, A2UIPayload):
            return
        base_model = dict(rec.payload.data_model)
        args = resolve_binding_args(binding, event_context=None, data_model=base_model)
        err_text: str | None = None
        raw: Any = None
        try:
            raw = await self._invoke_mcp_tool(binding.tool, args, thread_id)
        except Exception as exc:
            err_text = str(exc).strip() or type(exc).__name__
        normalized = None if err_text is not None else normalize_mcp_result(raw)
        await self._apply_tool_outcome(
            thread_id=thread_id,
            instance_id=instance_id,
            action_id=action_id,
            label=action_id,
            binding=binding,
            base_model=base_model,
            handler_code=rec.payload.handler_code,
            placement="canvas",
            actor="user",
            args=args,
            result=normalized,
            error=err_text,
        )
