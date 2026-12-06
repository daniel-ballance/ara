"""YAML-spec adapter for `pydantic_ai_harness.repair_tool_arguments.RepairToolArguments`.

SHIM(pydantic-ai-harness): `RepairToolArguments` is not re-exported at top-level
`pydantic_ai_harness` and is not a `@dataclass` (required by `Agent.from_spec`).
Remove when: `pydantic_ai_harness` exports `RepairToolArguments` at top level as
a spec-loadable dataclass capability.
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
