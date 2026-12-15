"""YAML-spec adapter for `pydantic_ai_harness.Skills` with `~` expansion and `ArtifactScanner`.

SHIM(pydantic-ai-harness): `Skills` intentionally leaves leading `~` unexpanded
because a workspace may be a remote sandbox with its own home directory, and
`Skills.from_spec` does not yet accept a YAML `scanner:` option.
Remove when: `pydantic_ai_harness.Skills` supports `expand_user` (or local `~`
expansion) and serializable `scanner:` in `from_spec()`.
"""

from collections.abc import Sequence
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
            directories: str | Path | Sequence[str | Path],
            *,
            scanner: bool | dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> harness.Skills:
            from ara.agent_spec import active_spec_read_only
            from ara.packages import discover_resource_subdirs

            if isinstance(directories, (str, Path)):
                expanded: str | Path | list[str] = str(Path(directories).expanduser())
            else:
                expanded = [str(Path(d).expanduser()) for d in directories]
            parsed_scanner = parse_artifact_scanner(scanner)
            base = harness.Skills(directories=expanded, scanner=parsed_scanner, **kwargs)

            # Hard read-only specs (e.g. `review.yaml`) do not pull external package skills.
            if active_spec_read_only():
                return base

            extra_dirs = [str(d) for _pkg, d in discover_resource_subdirs("skills")]
            builtin_skills_dir = Path(__file__).resolve().parents[2] / "skills"
            if builtin_skills_dir.is_dir():
                extra_dirs.append(str(builtin_skills_dir))
            if not extra_dirs:
                return base
            # Same-layer merge via `Skills.combine()`: preserves `base`'s `read_files`,
            # `scanner`, and directory precedence (workspace/user > pkg > bundled built-ins).
            extra_skills = harness.Skills(
                directories=extra_dirs,
                missing_directories="skip",
                duplicate_names="keep_first",
            )
            combined = harness.Skills.combine([base, extra_skills])
            assert isinstance(combined, harness.Skills)
            return combined

    return _SpecSkills
