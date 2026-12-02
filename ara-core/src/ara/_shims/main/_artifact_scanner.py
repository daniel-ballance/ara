"""Shared YAML parser for `pydantic_ai_harness.ArtifactScanner`.

SHIM(pydantic-ai-harness): `Memory.from_spec` and `Skills.from_spec` do not yet
accept a serializable `scanner:` field to construct an `ArtifactScanner`.
Remove when: `pydantic_ai_harness.Memory` and `Skills` support `scanner:` in
`from_spec()` natively.
"""

from __future__ import annotations

from typing import Any

lazy import pydantic_ai_harness as harness


def parse_artifact_scanner(spec: bool | dict[str, Any] | None) -> Any:
    """Convert YAML `scanner: true | false | {threats?, extra_patterns?}` into `ArtifactScanner | None`."""
    if spec is None or spec is False:
        return None
    if spec is True:
        return harness.ArtifactScanner()
    if isinstance(spec, dict):
        return harness.ArtifactScanner(**spec)
    raise ValueError(f"Expected boolean or mapping for `scanner`, got {spec!r}.")
