"""YAML-spec adapter for `pydantic_ai_harness.FallbackCompaction`.

SHIM(pydantic-ai-harness): `FallbackCompaction` is Python-only because its
`fallback_chain` expects live strategy instances rather than raw YAML dicts, and
`Agent.from_spec` requires custom capability classes to be dataclasses.
Remove when: `pydantic_ai_harness.FallbackCompaction` supports `from_spec()`
with nested YAML compaction entries natively.
"""

from dataclasses import dataclass
from typing import Any

lazy import pydantic_ai_harness as harness
from pydantic_ai.agent.spec import CapabilitySpec
from pydantic_ai.capabilities import AbstractCapability


def build_fallback_compaction_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable adapter for `FallbackCompaction` on demand."""

    # `Agent.from_spec` validates that every custom capability class is a dataclass.
    @dataclass
    class _SpecFallbackCompaction(harness.FallbackCompaction):
        @classmethod
        def get_serialization_name(cls) -> str:
            # Register under the original YAML name so the spec stays standard.
            return "FallbackCompaction"

        @classmethod
        def from_spec(
            cls, *, fallback_chain: list[Any], **kwargs: Any
        ) -> harness.FallbackCompaction:
            # Recursively convert each nested YAML entry (e.g. SummarizingCompaction,
            # SlidingWindowCompaction) into a real Harness strategy instance.
            strategies = []
            for item in fallback_chain:
                cs = CapabilitySpec.model_validate(item)
                sub_cls = getattr(harness, cs.name)
                args = cs.arguments
                if isinstance(args, dict):
                    strategies.append(sub_cls.from_spec(**args))
                elif args is None:
                    strategies.append(sub_cls.from_spec())
                else:
                    strategies.append(sub_cls.from_spec(args))
            return harness.FallbackCompaction(fallback_chain=strategies, **kwargs)

    return _SpecFallbackCompaction
