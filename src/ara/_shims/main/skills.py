"""YAML-spec adapter for `pydantic_ai_harness.Skills` with `~` expansion.

SHIM(pydantic-ai-harness): `Skills` intentionally leaves leading `~` unexpanded
because a workspace may be a remote sandbox with its own home directory.
Remove when: `pydantic_ai_harness.Skills` adds an explicit `expand_user` option
or `LocalWorkspace` resolves `~` automatically for local specs.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

lazy import pydantic_ai_harness as harness
from pydantic_ai.capabilities import AbstractCapability


def build_skills_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable adapter for `Skills` that expands `~` in directories."""

    @dataclass(init=False)
    class _SpecSkills(harness.Skills):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "Skills"

        @classmethod
        def from_spec(
            cls, *, directories: str | Path | list[str | Path], **kwargs: Any
        ) -> harness.Skills:
            if isinstance(directories, (str, Path)):
                expanded: str | Path | list[str] = str(Path(directories).expanduser())
            else:
                expanded = [str(Path(d).expanduser()) for d in directories]
            return harness.Skills(directories=expanded, **kwargs)

    return _SpecSkills
