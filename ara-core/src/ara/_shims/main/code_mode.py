"""YAML-spec adapter for `pydantic_ai_harness.CodeMode` honoring `unless_tool_kind`.

SHIM(pydantic-ai-harness): supersession filtering happens too late for `run_code`.
Remove when: `pydantic_ai_harness.CodeModeToolset` drops `unless_tool_kind`-superseded tools.

`pydantic_ai.tool_manager._drop_superseded_tools` runs on top-level tools after
`CodeModeToolset.get_tools()` has already folded wrapped tools into `run_code`'s catalog. As a result, tools declaring `unless_tool_kind`
(such as `ToolOutputLimits`'s `read_tool_result` and `grep_tool_result`, which
step aside for `FileSystem`'s `read_file`) still appear inside `run_code` even
though `ToolOutputLimits` directs the model to `read_file(path=...)`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

lazy import pydantic_ai_harness as harness
from pydantic_ai._run_context import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.tool_manager import _drop_superseded_tools
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool, WrapperToolset


class _DropSupersededToolset(WrapperToolset[Any]):
    """Filter `unless_tool_kind`-superseded tools before `CodeMode` catalogs them."""

    async def get_tools(self, ctx: RunContext[Any]) -> dict[str, ToolsetTool[Any]]:
        return _drop_superseded_tools(await super().get_tools(ctx))


def build_code_mode_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable `CodeMode` subclass that drops superseded tools."""

    @dataclass(init=False)
    class _SpecCodeMode(harness.CodeMode):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "CodeMode"

        def get_wrapper_toolset(
            self, toolset: AbstractToolset[Any]
        ) -> AbstractToolset[Any] | None:
            return super().get_wrapper_toolset(_DropSupersededToolset(toolset))

    return _SpecCodeMode
