"""YAML-spec adapter for `pydantic_ai_harness.Skills` with `~` expansion and `ArtifactScanner`.

SHIM(pydantic-ai-harness): `Skills` intentionally leaves leading `~` unexpanded
because a workspace may be a remote sandbox with its own home directory, and
`Skills.from_spec` does not yet accept a YAML `scanner:` option.
Remove when: `pydantic_ai_harness.Skills` supports `expand_user` (or local `~`
expansion) and serializable `scanner:` in `from_spec()`.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

lazy import pydantic_ai_harness as harness
from pydantic_ai.capabilities import AbstractCapability

from ara._shims.main._artifact_scanner import parse_artifact_scanner


def build_skills_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable adapter for `Skills` that expands `~` and parses `scanner:`."""

    @dataclass(init=False)
    class _SpecSkills(harness.Skills):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "Skills"

        @classmethod
        def from_spec(
            cls,
            *,
            directories: str | Path | list[str | Path],
            scanner: bool | dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> harness.Skills:
            if isinstance(directories, (str, Path)):
                expanded: str | Path | list[str] = str(Path(directories).expanduser())
            else:
                expanded = [str(Path(d).expanduser()) for d in directories]
            parsed_scanner = parse_artifact_scanner(scanner)
            return harness.Skills(directories=expanded, scanner=parsed_scanner, **kwargs)

    return _SpecSkills
