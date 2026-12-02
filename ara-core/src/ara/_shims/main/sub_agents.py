"""YAML-spec adapter for `pydantic_ai_harness.SubAgents` + `TaskControl` + Ara prefix resolution.

SHIM(pydantic-ai-harness): `SubAgents.from_spec` does not convert nested YAML
`models:` dicts (`{model, description?, settings?}`) into `ModelOption` objects,
does not construct `TaskControl` from YAML `task_control:`, and leaves leading
`~` unexpanded in `agent_folders`.
Remove when: `pydantic_ai_harness.SubAgents` parses `ModelOption` and
`TaskControl` natively in `from_spec()`.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.settings import ModelSettings

from ara._shims.main._models import AraModelResolver


def build_sub_agents_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable adapter for `SubAgents` with `ModelOption`, `TaskControl`, and Ara resolution."""
    from pydantic_ai_harness.sub_agents import ModelOption, SubAgents, TaskControl

    @dataclass(init=False)
    class _SpecSubAgents(SubAgents):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "SubAgents"

        @classmethod
        def from_spec(
            cls,
            *,
            models: dict[str, Any] | None = None,
            agent_folders: str | Path | list[str | Path] | None = None,
            task_control: bool | dict[str, Any] | None = None,
            shared_capabilities: list[Any] | None = None,
            **kwargs: Any,
        ) -> SubAgents:
            parsed_models: dict[str, str | ModelOption] = {}
            for key, value in (models or {}).items():
                if isinstance(value, dict):
                    raw_settings = value.get("settings")
                    model_settings = (
                        ModelSettings(**raw_settings)
                        if isinstance(raw_settings, dict)
                        else None
                    )
                    parsed_models[key] = ModelOption(
                        value["model"],
                        description=value.get("description"),
                        settings=model_settings,
                    )
                else:
                    parsed_models[key] = value

            expanded_folders: str | list[str] | None
            if agent_folders is None:
                expanded_folders = None
            elif isinstance(agent_folders, (str, Path)):
                expanded_folders = str(Path(agent_folders).expanduser())
            else:
                expanded_folders = [str(Path(folder).expanduser()) for folder in agent_folders]

            parsed_task_control: TaskControl | None
            if task_control is None or task_control is False:
                parsed_task_control = None
            elif task_control is True:
                parsed_task_control = TaskControl()
            elif isinstance(task_control, dict):
                parsed_task_control = TaskControl(**task_control)
            else:
                raise ValueError(
                    f"Expected boolean or mapping for `task_control`, got {task_control!r}."
                )

            shared = list(shared_capabilities or ())
            if not any(isinstance(cap, AraModelResolver) for cap in shared):
                shared.append(AraModelResolver())

            return SubAgents(
                models=parsed_models,
                agent_folders=expanded_folders,
                task_control=parsed_task_control,
                shared_capabilities=shared,
                **kwargs,
            )

    return _SpecSubAgents
