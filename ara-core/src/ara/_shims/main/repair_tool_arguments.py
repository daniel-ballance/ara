"""YAML-spec adapter for `pydantic_ai_harness.repair_tool_arguments.RepairToolArguments`.

SHIM(pydantic-ai-harness): `RepairToolArguments` is not re-exported at top-level
`pydantic_ai_harness` and is not a `@dataclass` (required by `Agent.from_spec`).
Remove when: `pydantic_ai_harness` exports `RepairToolArguments` at top level as
a spec-loadable dataclass capability.
"""

from dataclasses import dataclass
from typing import Any

from pydantic_ai.capabilities import AbstractCapability


def build_repair_tool_arguments_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable adapter for `RepairToolArguments` on demand."""
    from pydantic_ai_harness.repair_tool_arguments import RepairToolArguments

    @dataclass(init=False)
    class _SpecRepairToolArguments(RepairToolArguments):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "RepairToolArguments"

        @classmethod
        def from_spec(cls, **kwargs: Any) -> RepairToolArguments:
            return RepairToolArguments(**kwargs)

    return _SpecRepairToolArguments
