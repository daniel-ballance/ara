"""YAML-spec adapter for `pydantic_ai_harness.Memory` with `ArtifactScanner`.

SHIM(pydantic-ai-harness): `Memory.from_spec` supports `backend: sqlite` / `file`
/ `memory`, but does not yet accept a serializable `scanner:` option to attach an
`ArtifactScanner`.
Remove when: `pydantic_ai_harness.Memory.from_spec` accepts `scanner:` natively.
"""

from dataclasses import dataclass, replace
from typing import Any

lazy import pydantic_ai_harness as harness
from pydantic_ai.capabilities import AbstractCapability

from ara._shims.main._artifact_scanner import parse_artifact_scanner


def build_memory_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable adapter for `Memory` that parses `scanner:`."""

    @dataclass(init=False)
    class _SpecMemory(harness.Memory):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "Memory"

        @classmethod
        def from_spec(
            cls,
            *,
            scanner: bool | dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> harness.Memory:
            mem = harness.Memory.from_spec(**kwargs)
            parsed_scanner = parse_artifact_scanner(scanner)
            return replace(mem, scanner=parsed_scanner) if parsed_scanner is not None else mem

    return _SpecMemory
