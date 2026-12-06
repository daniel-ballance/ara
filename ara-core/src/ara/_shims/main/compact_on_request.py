"""YAML-spec adapter for `pydantic_ai_harness.CompactOnRequest`.

SHIM(pydantic-ai-harness): `CompactOnRequest` expects a live `CompactionStrategy`
instance in `strategy=` rather than a raw YAML capability mapping.
Remove when: `pydantic_ai_harness.CompactOnRequest` parses nested YAML
`strategy:` entries natively in `from_spec()`.
"""

from dataclasses import dataclass
from typing import Any

lazy import pydantic_ai_harness as harness
from pydantic_ai.capabilities import AbstractCapability

from ara._shims.main.fallback_compaction import resolve_compaction_strategy


def build_compact_on_request_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable adapter for `CompactOnRequest` on demand."""

    @dataclass(init=False)
    class _SpecCompactOnRequest(harness.CompactOnRequest):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "CompactOnRequest"

        @classmethod
        def from_spec(cls, *, strategy: Any, **kwargs: Any) -> harness.CompactOnRequest:
            parsed_strategy = resolve_compaction_strategy(strategy)
            return harness.CompactOnRequest(strategy=parsed_strategy, **kwargs)

    return _SpecCompactOnRequest
