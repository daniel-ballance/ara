"""YAML-spec adapter for `pydantic_ai_harness.SubAgents` + Ara prefix resolution.

SHIM(pydantic-ai-harness): `SubAgents.from_spec` does not convert nested YAML
`models:` dicts (`{model, description?, settings?}`) into `ModelOption` objects.
Remove when: `pydantic_ai_harness.SubAgents` parses `ModelOption` dicts natively.

SHIM(pydantic-ai): Core `Agent` / `SubAgents` only resolves built-in provider
prefixes, so `AraModelResolver` is injected into `shared_capabilities` to resolve
Ara custom prefixes (`chatgpt:`, `x:`, `claude:`, `google-ai:`) in delegates.
Remove when: `pydantic_ai` supports global/entrypoint custom provider registration.
"""

from dataclasses import dataclass
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model, ModelResolutionContext
from pydantic_ai.settings import ModelSettings

from ara.providers import is_ara_model, resolve_model


@dataclass
class AraModelResolver(AbstractCapability[Any]):
    """Resolve Ara custom provider prefixes (`chatgpt:`, `x:`, `claude:`, `google-ai:`).

    Attached to `SubAgents.shared_capabilities` so delegated sub-agents can pick
    Ara-prefixed models from the YAML `models:` menu in interactive Pax, remote
    web, headless `-p`, and standalone runs alike.
    """

    async def resolve_model_id(
        self,
        ctx: ModelResolutionContext[Any],
        *,
        model_id: str,
    ) -> Model | None:
        del ctx
        if is_ara_model(model_id):
            return resolve_model(model_id)
        return None


def build_sub_agents_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable adapter for `SubAgents` with `ModelOption` & Ara model resolution."""
    from pydantic_ai_harness.sub_agents import ModelOption, SubAgents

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

            shared = list(shared_capabilities or ())
            if not any(isinstance(cap, AraModelResolver) for cap in shared):
                shared.append(AraModelResolver())

            return SubAgents(
                models=parsed_models,
                shared_capabilities=shared,
                **kwargs,
            )

    return _SpecSubAgents
