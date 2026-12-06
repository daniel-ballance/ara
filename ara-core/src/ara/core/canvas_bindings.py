"""Compatibility facade for declarative Canvas MCP bindings."""

from ara.core.canvas.binding_spec import (
    MAX_INPUT_MAP_ENTRIES as MAX_INPUT_MAP_ENTRIES,
    MAX_REFRESH_ON_TOOLS as MAX_REFRESH_ON_TOOLS,
    MAX_TOOL_BINDINGS_PER_TILE as MAX_TOOL_BINDINGS_PER_TILE,
    ToolBinding as ToolBinding,
    tool_name_matches as tool_name_matches,
    validate_tool_bindings as validate_tool_bindings,
)
from ara.core.canvas.pointers import (
    get_json_pointer as get_json_pointer,
    set_json_pointer as set_json_pointer,
    validate_json_pointer as validate_json_pointer,
)
from ara.core.codrive.activity import CanvasActivityEvent as CanvasActivityEvent
from ara.core.codrive.args import (
    MAX_RESULT_PAYLOAD_BYTES as MAX_RESULT_PAYLOAD_BYTES,
    compact_args_preview as compact_args_preview,
    normalize_mcp_result as normalize_mcp_result,
    resolve_binding_args as resolve_binding_args,
    summarize_tool_result as summarize_tool_result,
)
from ara.core.codrive.execution import CanvasToolBindingExecutor as CanvasToolBindingExecutor
from ara.core.codrive.policy import (
    ResolvedMCPToolInfo as ResolvedMCPToolInfo,
    should_require_confirmation as should_require_confirmation,
)
from ara.core.protocol import CANVAS_ACTIVITY_EVENT_NAME as CANVAS_ACTIVITY_EVENT_NAME
