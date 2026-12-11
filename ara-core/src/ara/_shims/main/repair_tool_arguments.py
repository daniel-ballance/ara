"""YAML-spec adapter for `pydantic_ai_harness.repair_tool_arguments.RepairToolArguments`.

SHIM(pydantic-ai-harness): Harness 0.77 lacks a top-level spec-loadable
`RepairToolArguments`. In 0.80 resolving the export eagerly loads `json_repair`.
Remove when: the native YAML capability passes
`test_yaml_argument_repair_loads_on_first_run` without this adapter.
"""

from dataclasses import dataclass
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.tools import RunContext


@dataclass(init=False)
class SpecRepairToolArguments(AbstractCapability[Any]):
    @classmethod
    def get_serialization_name(cls) -> str:
        return "RepairToolArguments"

    async def for_run(self, ctx: RunContext[Any]) -> AbstractCapability[Any]:
        # Keep json_repair out of spec construction and reuse Harness's validation hook
        # and history writeback once the agent starts a run.
        from pydantic_ai_harness.repair_tool_arguments import RepairToolArguments

        return RepairToolArguments()
