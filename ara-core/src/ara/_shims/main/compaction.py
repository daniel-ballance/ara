"""SHIM(pydantic-ai): YAML thresholds cannot reference a strategy by identity.
Remove when: CompactionThreshold.from_spec accepts a scoped capability.
"""

from dataclasses import dataclass, replace
from typing import Any

from pydantic_ai.capabilities import AbstractCapability, CombinedCapability, CompactionThreshold
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.tools import RunContext
from pydantic_ai_harness import ClearToolResults


@dataclass
class SpecCompactionThreshold(CompactionThreshold):
    """Keep Harness's previous 200k fallback for models with no window metadata."""

    @classmethod
    def get_serialization_name(cls) -> str:
        return "CompactionThreshold"

    async def prepare_model_request(
        self, ctx: RunContext[Any], request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        threshold = self
        if self.tokens is None and self.context_window is None and request_context.model.context_window is None:
            threshold = replace(self, context_window=200_000)
        return await CompactionThreshold.prepare_model_request(threshold, ctx, request_context)


@dataclass(init=False)
class SpecClearToolResults(ClearToolResults):
    @classmethod
    def get_serialization_name(cls) -> str:
        return "ClearToolResults"

    @classmethod
    def from_spec(cls, *, max_fraction: float | None = None, **kwargs: Any) -> AbstractCapability[Any]:
        clear = ClearToolResults(**kwargs)
        if max_fraction is None:
            return clear
        return CombinedCapability([SpecCompactionThreshold(fraction=max_fraction, capability=clear), clear])
